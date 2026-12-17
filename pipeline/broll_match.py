"""B-roll matching: audio/*_segments.json -> audio/*_broll.json, footage_cache/*.mp4

For each segment, searches Pexels for candidate clips, then uses a single
batched Claude Code CLI call to rank/select the best match per segment (per
CLAUDE.md convention: batch LLM calls across segments rather than one call
each). Downloads the selected clip to footage_cache/, deduped by Pexels clip
ID, and tracks usage in footage_cache/usage_log.json.

Search stays "landscape" orientation deliberately - most Pexels stock footage
is 16:9, and assemble.py center-crops to the template's square/vertical
aspect ratio rather than expecting pre-cropped source clips (see spec.md 3.5).
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AUDIO_DIR = PROJECT_ROOT / "audio"
FOOTAGE_DIR = PROJECT_ROOT / "footage_cache"
USAGE_LOG_PATH = FOOTAGE_DIR / "usage_log.json"

PEXELS_SEARCH_URL = "https://api.pexels.com/videos/search"
CANDIDATES_PER_QUERY = 5  # per keyword - kept lower than the old single-query 10 since results are now merged across keywords
KEYWORDS_PER_SEGMENT = 3  # search with up to this many of a segment's keywords, not just the first
MAX_CANDIDATES_AFTER_MERGE = 15  # cap the merged/deduped pool so the ranking prompt stays a reasonable size
MIN_DIMENSION = 1440  # matches templates/default.json width/height - avoid downloading/upscaling smaller sources


def load_api_key() -> str:
    load_dotenv(PROJECT_ROOT / ".env")
    key = os.environ.get("PEXELS_API_KEY")
    if not key:
        raise RuntimeError("PEXELS_API_KEY not set - copy .env.example to .env and fill it in")
    return key


def describe_video(video: dict) -> str:
    """Pexels video objects don't carry descriptive tags; the URL slug does
    (e.g. .../video/close-up-of-woman-typing-on-laptop-3209828/)."""
    tags = video.get("tags") or []
    if tags:
        return ", ".join(tags)
    url = video.get("url", "")
    match = re.search(r"/video/([a-z0-9-]+)-\d+/?$", url)
    if match:
        return match.group(1).replace("-", " ")
    return f"video {video.get('id')}"


def search_candidates(keyword: str, api_key: str) -> list:
    resp = requests.get(
        PEXELS_SEARCH_URL,
        headers={"Authorization": api_key},
        params={"query": keyword, "per_page": CANDIDATES_PER_QUERY, "orientation": "landscape"},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json().get("videos", [])


def search_candidates_multi_keyword(keywords: list, api_key: str) -> list:
    """Search Pexels once per keyword (up to KEYWORDS_PER_SEGMENT) instead of only
    the segment's first keyword, then merge results deduped by video id. A single
    keyword often misses relevant clips that a different keyword for the same
    segment would surface - e.g. "hiring interview room" and "startup founder in
    office" return different pools for the same segment."""
    seen_ids = set()
    merged = []
    for keyword in keywords[:KEYWORDS_PER_SEGMENT]:
        for video in search_candidates(keyword, api_key):
            if video["id"] not in seen_ids:
                seen_ids.add(video["id"])
                merged.append(video)
    return merged[:MAX_CANDIDATES_AFTER_MERGE]


def pick_video_file(video: dict):
    """Pick the smallest mp4 file that still covers MIN_DIMENSION on both axes,
    to avoid downloading footage far larger than the template's render resolution
    needs (see templates/default.json width/height).

    If NO file meets MIN_DIMENSION, fall back to the LARGEST available file, not
    the smallest - a bug here previously picked the smallest file in the fallback
    case too, silently handing assemble.py a 426x240 clip to blow up to 1440x1440,
    which is exactly the blurry/pixelated result this function exists to prevent.
    """
    files = [f for f in video.get("video_files", []) if f.get("file_type") == "video/mp4"]
    if not files:
        return None
    candidates = [f for f in files if min(f.get("width", 0), f.get("height", 0)) >= MIN_DIMENSION]
    if candidates:
        return min(candidates, key=lambda f: f.get("width", 0) * f.get("height", 0))
    return max(files, key=lambda f: f.get("width", 0) * f.get("height", 0))


def has_high_res_file(video: dict) -> bool:
    """Whether this video has at least one file meeting MIN_DIMENSION - used to
    filter candidates before ranking, so the LLM never picks a video that would
    need upscaling regardless of how well it matches the segment."""
    files = [f for f in video.get("video_files", []) if f.get("file_type") == "video/mp4"]
    return any(min(f.get("width", 0), f.get("height", 0)) >= MIN_DIMENSION for f in files)


def build_ranking_prompt(segments_with_candidates: list, usage_log: dict) -> str:
    parts = [
        "For each script segment below, pick the video clip (by its candidate "
        "index) that best visually matches what's being said. Each candidate "
        "shows how many times it's already been used elsewhere in this project - "
        "when two candidates are similarly relevant, prefer the less-used one to "
        "avoid repeating the same footage across videos.\n"
    ]
    for item in segments_with_candidates:
        seg = item["segment"]
        parts.append(f'\nSegment {seg["id"]}: "{seg["text"]}"')
        parts.append(f'Keywords: {", ".join(seg["keywords"])}')
        for i, (desc, video) in enumerate(zip(item["descriptions"], item["videos"])):
            used_count = usage_log.get(str(video["id"]), {}).get("used_count", 0)
            parts.append(f"  [{i}] {desc} (used {used_count}x before)")
    parts.append(
        "\n\nReturn ONLY a raw JSON array, no markdown code fences, no explanation, "
        'in this exact shape: [{"segment_id": 0, "best_index": 2}, ...] '
        "- one entry per segment, in segment order."
    )
    return "\n".join(parts)


def call_claude_cli(prompt: str) -> str:
    result = subprocess.run(
        [
            "claude",
            "-p",
            "--output-format",
            "json",
            "--max-turns",
            "1",
            "--append-system-prompt",
            "Respond with raw JSON only. No markdown code fences. No explanation before or after the JSON.",
            prompt,
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    if result.returncode != 0:
        raise RuntimeError(f"claude CLI failed (exit {result.returncode}): {result.stderr.strip()}")
    outer = json.loads(result.stdout)
    # Newer CLI versions return a list of events; the answer is in the "result" event.
    if isinstance(outer, list):
        outer = next((e for e in reversed(outer) if e.get("type") == "result"), {})
    text = outer.get("result", "")
    if not text:
        raise RuntimeError(f"claude CLI returned no result field: {result.stdout[:500]}")
    return text


def extract_json_array(text: str) -> list:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```", 2)[1]
        if text.startswith("json"):
            text = text[len("json"):]
        text = text.strip()
    return json.loads(text)


def load_usage_log() -> dict:
    if USAGE_LOG_PATH.exists():
        return json.loads(USAGE_LOG_PATH.read_text(encoding="utf-8"))
    return {}


def save_usage_log(log: dict):
    USAGE_LOG_PATH.write_text(json.dumps(log, indent=2), encoding="utf-8")


def download_clip(video_file: dict, clip_id: str) -> Path:
    # Filename includes resolution so a later MIN_DIMENSION increase re-downloads
    # a sharper file instead of silently reusing a smaller cached one.
    w, h = video_file.get("width", 0), video_file.get("height", 0)
    local_path = FOOTAGE_DIR / f"{clip_id}_{w}x{h}.mp4"
    if local_path.exists():
        return local_path
    resp = requests.get(video_file["link"], timeout=60)
    resp.raise_for_status()
    local_path.write_bytes(resp.content)
    return local_path


def main():
    if len(sys.argv) != 2:
        print("Usage: uv run python pipeline/broll_match.py <name>", file=sys.stderr)
        sys.exit(1)

    name = sys.argv[1]
    segments_path = AUDIO_DIR / f"{name}_segments.json"
    if not segments_path.exists():
        print(f"Segments file not found: {segments_path} (run segment.py first)", file=sys.stderr)
        sys.exit(1)

    api_key = load_api_key()
    segments = json.loads(segments_path.read_text(encoding="utf-8"))

    # Hybrid mode: segments tagged "diagram" in visuals.json need no stock footage.
    visuals_path = AUDIO_DIR / f"{name}_visuals.json"
    if visuals_path.exists():
        visuals = json.loads(visuals_path.read_text(encoding="utf-8"))
        diagram_ids = {v["segment_id"] for v in visuals if v["mode"] == "diagram"}
        segments = [seg for seg in segments if seg["id"] not in diagram_ids]
        print(f"{len(diagram_ids)} diagram segment(s) skipped, matching {len(segments)} stock segment(s)")
        if not segments:
            (AUDIO_DIR / f"{name}_broll.json").write_text("[]", encoding="utf-8")
            print("All segments are diagrams - no B-roll needed")
            return

    segments_with_candidates = []
    for seg in segments:
        keywords = seg["keywords"] or [seg["text"][:50]]
        videos = search_candidates_multi_keyword(keywords, api_key)
        if not videos:
            print(f"WARNING: no Pexels results for segment {seg['id']} keywords {keywords}", file=sys.stderr)

        # Filter out videos with no file meeting MIN_DIMENSION before ranking, so
        # the LLM never picks a clip that would need upscaling. Fall back to the
        # unfiltered list only if that would leave a segment with zero candidates.
        high_res_videos = [v for v in videos if has_high_res_file(v)]
        if videos and not high_res_videos:
            print(
                f"WARNING: segment {seg['id']} keywords {keywords} have no clip >= {MIN_DIMENSION}px - "
                "using best available anyway",
                file=sys.stderr,
            )
        videos = high_res_videos or videos

        descriptions = [describe_video(v) for v in videos]
        segments_with_candidates.append({"segment": seg, "videos": videos, "descriptions": descriptions})

    usable = [item for item in segments_with_candidates if item["videos"]]
    if not usable:
        raise RuntimeError("No Pexels results for any segment - check PEXELS_API_KEY and keywords")

    usage_log = load_usage_log()

    prompt = build_ranking_prompt(usable, usage_log)
    response_text = call_claude_cli(prompt)
    rankings = extract_json_array(response_text)
    ranking_by_segment = {r["segment_id"]: r["best_index"] for r in rankings}

    FOOTAGE_DIR.mkdir(parents=True, exist_ok=True)

    broll = []
    for item in segments_with_candidates:
        seg = item["segment"]
        videos = item["videos"]
        if not videos:
            continue
        best_index = ranking_by_segment.get(seg["id"])
        if best_index is None or not (0 <= best_index < len(videos)):
            print(
                f"WARNING: no valid ranking returned for segment {seg['id']} - "
                "defaulting to the first candidate",
                file=sys.stderr,
            )
            best_index = 0
        video = videos[best_index]
        clip_id = str(video["id"])
        video_file = pick_video_file(video)
        if not video_file:
            print(f"WARNING: no usable mp4 file for clip {clip_id} (segment {seg['id']})", file=sys.stderr)
            continue

        local_path = download_clip(video_file, clip_id)
        rel_path = str(local_path.relative_to(PROJECT_ROOT))

        entry = usage_log.get(clip_id, {"used_count": 0, "last_used_segment": None})
        entry["used_count"] += 1
        entry["last_used_segment"] = seg["id"]
        usage_log[clip_id] = entry

        broll.append({
            "segment_id": seg["id"],
            "clip_id": clip_id,
            "local_path": rel_path,
            "clip_duration": video.get("duration", 0),
        })

    save_usage_log(usage_log)

    out_path = AUDIO_DIR / f"{name}_broll.json"
    out_path.write_text(json.dumps(broll, indent=2), encoding="utf-8")

    print(f"Wrote {len(broll)} B-roll matches to {out_path}")


if __name__ == "__main__":
    main()
