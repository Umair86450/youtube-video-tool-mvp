"""Voiceover + timestamps: audio/*_segments.json -> audio/*.mp3, audio/*_timestamps.json

Uses Edge-TTS (free, local) to generate the voiceover and capture word-boundary
timestamps natively - no separate forced-alignment tool needed (see
docs/architecture.md decision: TTS-native timestamps over Whisper/paid alignment).

Edge-TTS specifics that matter here (verified against the 7.2.8 API, still true in 7.4.2):
- `boundary="WordBoundary"` must be passed explicitly - the library default is
  sentence-level, which is too coarse for per-word caption sync.
- `offset`/`duration` on WordBoundary chunks are in 100-nanosecond ticks, so
  seconds = value / 1e7 (confirmed against edge_tts.submaker's own conversion).
"""

import asyncio
import json
import os
import sys
from pathlib import Path

import edge_tts
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AUDIO_DIR = PROJECT_ROOT / "audio"

load_dotenv(PROJECT_ROOT / ".env")
# Any Edge-TTS voice name; set TTS_VOICE in .env to change it (see .env.example)
VOICE = os.environ.get("TTS_VOICE") or "en-US-GuyNeural"
# Speaking speed, e.g. "-10%" is slower, "+0%" is normal. Set TTS_RATE in .env to change it.
RATE = os.environ.get("TTS_RATE") or "-10%"
TICKS_PER_SECOND = 1e7


def normalize(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


def build_char_to_segment_map(segments: list) -> tuple[str, list]:
    """Flatten segment texts into one normalized string plus a segment_id per character.

    Edge-TTS splits words differently from str.split() (hyphens, numbers,
    punctuation), so we match on characters, not word counts.
    """
    chars = []
    char_segment_ids = []
    for seg in segments:
        norm = normalize(seg["text"])
        chars.append(norm)
        char_segment_ids.extend([seg["id"]] * len(norm))
    return "".join(chars), char_segment_ids


async def synthesize(full_text: str, out_mp3: Path) -> list:
    """Generate speech audio, return the list of WordBoundary chunks in order."""
    communicate = edge_tts.Communicate(full_text, VOICE, rate=RATE, boundary="WordBoundary")
    word_boundaries = []
    with open(out_mp3, "wb") as f:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                word_boundaries.append(chunk)
    return word_boundaries


def compute_segment_timestamps(word_boundaries: list, script_chars: str, char_segment_ids: list) -> list:
    expected_ids = sorted(set(char_segment_ids))

    segment_bounds = {}
    segment_words = {}
    cursor = 0
    unmatched = []
    for wb in word_boundaries:
        word = normalize(wb["text"])
        if not word:
            continue
        pos = script_chars.find(word, cursor)
        # Only accept a match close to where we are, so a common word like "and"
        # can't jump ahead and skip a whole segment.
        if pos == -1 or pos - cursor > 40:
            unmatched.append(wb["text"])
            continue
        cursor = pos + len(word)
        seg_id = char_segment_ids[pos]

        start = wb["offset"] / TICKS_PER_SECOND
        end = (wb["offset"] + wb["duration"]) / TICKS_PER_SECOND
        segment_words.setdefault(seg_id, []).append(
            {"text": wb["text"], "start": round(start, 2), "end": round(end, 2)}
        )
        if seg_id not in segment_bounds:
            segment_bounds[seg_id] = [start, end]
        else:
            segment_bounds[seg_id][0] = min(segment_bounds[seg_id][0], start)
            segment_bounds[seg_id][1] = max(segment_bounds[seg_id][1], end)

    if unmatched:
        print(f"WARNING: {len(unmatched)} spoken word(s) not matched to the script: {unmatched}", file=sys.stderr)

    missing_ids = [seg_id for seg_id in expected_ids if seg_id not in segment_bounds]
    if missing_ids:
        print(
            f"WARNING: segment(s) {missing_ids} have no words in the synthesized "
            "audio and are missing from timestamps.json entirely - they will be "
            "silently skipped by assemble.py. Re-run segment.py/tts.py if this "
            "looks wrong.",
            file=sys.stderr,
        )

    return [
        {
            "segment_id": seg_id,
            "start": round(bounds[0], 2),
            "end": round(bounds[1], 2),
            "words": segment_words[seg_id],
        }
        for seg_id, bounds in sorted(segment_bounds.items())
    ]


def main():
    if len(sys.argv) != 2:
        print("Usage: uv run python pipeline/tts.py <name>", file=sys.stderr)
        sys.exit(1)

    name = sys.argv[1]
    segments_path = AUDIO_DIR / f"{name}_segments.json"
    if not segments_path.exists():
        print(f"Segments file not found: {segments_path} (run segment.py first)", file=sys.stderr)
        sys.exit(1)

    segments = json.loads(segments_path.read_text(encoding="utf-8"))
    full_text = " ".join(seg["text"] for seg in segments)
    script_chars, char_segment_ids = build_char_to_segment_map(segments)

    out_mp3 = AUDIO_DIR / f"{name}.mp3"
    word_boundaries = asyncio.run(synthesize(full_text, out_mp3))

    if not word_boundaries:
        raise RuntimeError("Edge-TTS returned no word-boundary events - check voice name/network")

    timestamps = compute_segment_timestamps(word_boundaries, script_chars, char_segment_ids)

    out_json = AUDIO_DIR / f"{name}_timestamps.json"
    out_json.write_text(json.dumps(timestamps, indent=2), encoding="utf-8")

    print(f"Wrote voiceover to {out_mp3}")
    print(f"Wrote {len(timestamps)} segment timestamps to {out_json}")


if __name__ == "__main__":
    main()
