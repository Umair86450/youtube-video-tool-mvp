"""Video assembly: segments + timestamps + broll + template -> output/{draft,final}/*.mp4

Per-segment approach: each segment's B-roll clip is independently trimmed,
center-cropped to the template's square aspect ratio, fade-in/out'd, and has
its caption burned in - then all segment clips are concatenated (concat
demuxer) and muxed with the voiceover (+ optional ducked music).

Caption rendering uses Pillow + ffmpeg's `overlay` filter instead of
ffmpeg's `drawtext` - this machine's ffmpeg build (regular Homebrew formula,
not ffmpeg-full) has no libfreetype/drawtext support (verified: `ffmpeg
-filters` doesn't list it). Rendering captions as transparent PNGs sidesteps
that entirely and also gives full styling control. See ~/.claude/skills/
ffmpeg-recipes/SKILL.md for the underlying crop/scale/fade/ducking patterns.

Segment clip durations are computed from gaps between consecutive segment
START times (not each segment's own start/end span) - TTS naturally leaves
a pause between sentences, and using only (end - start) per segment would
silently drop that pause from the video track, causing audio/video drift
that compounds across the video. Extending each clip to the next segment's
start absorbs the pause and keeps video and voiceover exactly aligned.
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AUDIO_DIR = PROJECT_ROOT / "audio"
OUTPUT_DIR = PROJECT_ROOT / "output"
TEMPLATES_DIR = PROJECT_ROOT / "templates"
MUSIC_DIR = TEMPLATES_DIR / "music"

MODE_SETTINGS = {
    "draft": {"scale": 0.5, "preset": "ultrafast", "crf": 28},
    "final": {"scale": 1.0, "preset": "slow", "crf": 18},
}

FALLBACK_FONTS = [
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",  # macOS
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",  # Linux (common)
    "C:\\Windows\\Fonts\\arialbd.ttf",  # Windows
]


def resolve_font(template: dict) -> str:
    configured = template["font"]
    if Path(configured).exists():
        return configured
    for fallback in FALLBACK_FONTS:
        if Path(fallback).exists():
            print(
                f"WARNING: configured font '{configured}' not found on this machine - "
                f"using fallback '{fallback}'. Update templates/default.json's 'font' "
                "field to silence this.",
                file=sys.stderr,
            )
            return fallback
    raise RuntimeError(
        f"No usable font found. Configured: '{configured}'. Tried fallbacks: "
        f"{FALLBACK_FONTS}. Set templates/default.json's 'font' to a valid .ttf "
        "path on this machine."
    )


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def compute_segment_durations(timestamps: list) -> dict:
    """duration[i] = start[i+1] - start[i] for all but the last segment,
    which uses its own (end - start). Absorbs inter-sentence pauses into the
    preceding segment's clip instead of dropping them."""
    ordered = sorted(timestamps, key=lambda t: t["segment_id"])
    durations = {}
    for i, ts in enumerate(ordered):
        if i + 1 < len(ordered):
            durations[ts["segment_id"]] = ordered[i + 1]["start"] - ts["start"]
        else:
            durations[ts["segment_id"]] = ts["end"] - ts["start"]
    return durations


def wrap_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list:
    words = text.split()
    lines = []
    current = ""
    for word in words:
        test = f"{current} {word}".strip()
        bbox = draw.textbbox((0, 0), test, font=font)
        if bbox[2] - bbox[0] <= max_width or not current:
            current = test
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def render_caption_png(text: str, template: dict, resolution: tuple, out_path: Path):
    w, h = resolution
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    font_size = max(int(template["font_size"] * (w / template["width"])), 10)
    font = ImageFont.truetype(template["font"], font_size)

    margin = int(w * 0.08)
    max_width = w - 2 * margin
    lines = wrap_text(draw, text, font, max_width)

    line_boxes = [draw.textbbox((0, 0), line, font=font) for line in lines]
    line_heights = [b[3] - b[1] for b in line_boxes]
    line_gap = int(font_size * 0.25)
    total_height = sum(line_heights) + line_gap * (len(lines) - 1)

    bottom_margin = int(h * 0.15)
    y = h - bottom_margin - total_height

    pad_x, pad_y = 20, 10
    for line, bbox, line_h in zip(lines, line_boxes, line_heights):
        line_w = bbox[2] - bbox[0]
        x = (w - line_w) // 2
        draw.rectangle(
            [x - pad_x, y - pad_y, x + line_w + pad_x, y + line_h + pad_y],
            fill=(0, 0, 0, 140),
        )
        draw.text((x, y - bbox[1]), line, font=font, fill=template["text_color"])
        y += line_h + line_gap

    img.save(out_path)


def compute_start_offset(clip_duration: float, needed_duration: float) -> float:
    """Many stock clips open on a slow/static/empty establishing shot before the
    actual subject enters frame - always starting playback at t=0 (the old
    behavior) means a short segment can end up entirely inside that dead intro
    and show nothing relevant for its whole duration. Skip a bit into the clip
    instead, but never so far that less than `needed_duration` remains before
    the clip ends, and never at all if the clip isn't longer than what's needed
    (in that case there's no slack to skip - the caller falls back to looping)."""
    if clip_duration <= needed_duration:
        return 0.0
    max_offset = clip_duration - needed_duration
    return max(0.0, min(clip_duration * 0.15, 2.0, max_offset))


def render_segment_clip(
    clip_path: Path, clip_duration: float, duration: float, resolution: tuple, caption_png: Path,
    transition_duration: float, preset: str, crf: int, out_path: Path,
):
    w, h = resolution
    fade_dur = min(transition_duration, max(duration / 2 - 0.01, 0.01))
    fade_out_start = max(duration - fade_dur, 0)

    bg_filter = (
        f"crop=ih:ih:(iw-ih)/2:0,"
        f"scale={w}:{h},"
        f"fade=t=in:st=0:d={fade_dur:.3f},"
        f"fade=t=out:st={fade_out_start:.3f}:d={fade_dur:.3f}"
    )
    filter_complex = f"[0:v]{bg_filter}[bg];[bg][1:v]overlay=0:0[out]"

    offset = compute_start_offset(clip_duration, duration)
    if offset > 0:
        # Clip has enough slack to skip past its opening - seek before decoding
        # (fast input seek) rather than looping, so -ss and -stream_loop are
        # never combined (their interaction on repeated seeks is not reliable).
        input_args = ["-ss", f"{offset:.3f}", "-i", str(clip_path)]
    else:
        # No slack (clip is shorter than the segment needs, or has no reported
        # duration) - must loop from the start to fill the required duration.
        input_args = ["-stream_loop", "-1", "-i", str(clip_path)]

    cmd = [
        "ffmpeg", "-y",
        *input_args,
        "-i", str(caption_png),
        "-filter_complex", filter_complex,
        "-map", "[out]",
        "-t", f"{duration:.3f}",
        "-an", "-r", "30",
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        str(out_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def concat_clips(clip_paths: list, out_path: Path):
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        for p in clip_paths:
            f.write(f"file '{p.resolve()}'\n")
        list_path = Path(f.name)

    try:
        cmd = [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0", "-i", str(list_path),
            "-c", "copy",
            str(out_path),
        ]
        subprocess.run(cmd, check=True, capture_output=True, text=True)
    finally:
        list_path.unlink(missing_ok=True)


def find_music_track():
    if not MUSIC_DIR.exists():
        return None
    tracks = sorted(MUSIC_DIR.glob("*.mp3"))
    return tracks[0] if tracks else None


def mux_audio(video_path: Path, voice_path: Path, music_path, out_path: Path):
    if music_path:
        cmd = [
            "ffmpeg", "-y",
            "-i", str(video_path), "-i", str(voice_path), "-i", str(music_path),
            "-filter_complex",
            "[2:a]volume=0.25[music_low];"
            "[music_low][1:a]sidechaincompress=threshold=0.05:ratio=8:attack=5:release=200[ducked];"
            "[1:a][ducked]amix=inputs=2:duration=first[aout]",
            "-map", "0:v", "-map", "[aout]",
            "-c:v", "copy", "-c:a", "aac", "-shortest",
            str(out_path),
        ]
    else:
        print("No track found in templates/music/ - rendering with voiceover only", file=sys.stderr)
        cmd = [
            "ffmpeg", "-y",
            "-i", str(video_path), "-i", str(voice_path),
            "-map", "0:v", "-map", "1:a",
            "-c:v", "copy", "-c:a", "aac", "-shortest",
            str(out_path),
        ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def main():
    if len(sys.argv) < 2:
        print("Usage: uv run python pipeline/assemble.py <name> [--mode draft|final]", file=sys.stderr)
        sys.exit(1)

    name = sys.argv[1]
    mode = "draft"
    if "--mode" in sys.argv:
        mode = sys.argv[sys.argv.index("--mode") + 1]
    if mode not in MODE_SETTINGS:
        print(f"Unknown mode '{mode}' - use draft or final", file=sys.stderr)
        sys.exit(1)

    segments_path = AUDIO_DIR / f"{name}_segments.json"
    timestamps_path = AUDIO_DIR / f"{name}_timestamps.json"
    broll_path = AUDIO_DIR / f"{name}_broll.json"
    voice_path = AUDIO_DIR / f"{name}.mp3"
    template_path = TEMPLATES_DIR / "default.json"

    for p in (segments_path, timestamps_path, broll_path, voice_path, template_path):
        if not p.exists():
            print(f"Missing required file: {p}", file=sys.stderr)
            sys.exit(1)

    segments = load_json(segments_path)
    timestamps = load_json(timestamps_path)
    broll = load_json(broll_path)
    template = load_json(template_path)
    template["font"] = resolve_font(template)  # resolved once, warns at most once per run

    settings = MODE_SETTINGS[mode]
    w = int(template["width"] * settings["scale"])
    h = int(template["height"] * settings["scale"])
    resolution = (w, h)

    durations = compute_segment_durations(timestamps)
    broll_by_seg = {b["segment_id"]: b for b in broll}
    text_by_seg = {s["id"]: s["text"] for s in segments}

    out_dir = OUTPUT_DIR / mode
    out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        segment_clip_paths = []

        for seg_id in sorted(durations.keys()):
            if seg_id not in broll_by_seg:
                print(f"WARNING: no B-roll for segment {seg_id} - skipping", file=sys.stderr)
                continue

            duration = durations[seg_id]
            if duration <= 0:
                print(
                    f"WARNING: segment {seg_id} has non-positive duration ({duration:.3f}s) - "
                    "skipping (likely caused by a word-count mismatch in tts.py - check its "
                    "warnings)",
                    file=sys.stderr,
                )
                continue

            clip_path = PROJECT_ROOT / broll_by_seg[seg_id]["local_path"]
            clip_duration = broll_by_seg[seg_id].get("clip_duration", 0)
            text = text_by_seg.get(seg_id, "")

            caption_png = tmp / f"caption_{seg_id}.png"
            render_caption_png(text, template, resolution, caption_png)

            seg_out = tmp / f"segment_{seg_id}.mp4"
            render_segment_clip(
                clip_path, clip_duration, duration, resolution, caption_png,
                template["transition_duration"], settings["preset"], settings["crf"], seg_out,
            )
            segment_clip_paths.append(seg_out)

        if not segment_clip_paths:
            raise RuntimeError("No segment clips were rendered - nothing to assemble")

        concatenated = tmp / "concatenated.mp4"
        concat_clips(segment_clip_paths, concatenated)

        music_path = find_music_track()
        out_path = out_dir / f"{name}.mp4"
        mux_audio(concatenated, voice_path, music_path, out_path)

    print(f"Wrote {mode} render to {out_path}")


if __name__ == "__main__":
    main()
