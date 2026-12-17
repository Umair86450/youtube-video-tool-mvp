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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import diagram_render  # noqa: E402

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


def render_caption_png(
    text: str, template: dict, resolution: tuple, out_path: Path, highlight_index: int | None = None,
):
    """Draw one caption frame. `highlight_index` is the word (by position in
    text.split()) drawn in the template's highlight_color; None = no highlight."""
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
    word_index = 0
    for line, bbox, line_h in zip(lines, line_boxes, line_heights):
        line_w = bbox[2] - bbox[0]
        x = (w - line_w) // 2
        draw.rectangle(
            [x - pad_x, y - pad_y, x + line_w + pad_x, y + line_h + pad_y],
            fill=(0, 0, 0, 140),
        )
        # Draw word by word so one word can use a different color. Each word's x
        # comes from the width of the text before it, so spacing stays natural.
        words_in_line = line.split()
        for i, word in enumerate(words_in_line):
            prefix = " ".join(words_in_line[:i]) + (" " if i else "")
            word_x = x + draw.textlength(prefix, font=font)
            color = template["highlight_color"] if word_index == highlight_index else template["text_color"]
            draw.text((word_x, y - bbox[1]), word, font=font, fill=color)
            word_index += 1
        y += line_h + line_gap

    img.save(out_path)


def build_caption_frames(text: str, words: list, seg_start: float, duration: float) -> list:
    """Return [(highlight_index, t_start, t_end)] covering 0..duration, relative
    to the segment clip. One entry per displayed word.

    TTS can split words differently from text.split() (numbers, hyphens), so each
    displayed word is mapped onto the TTS word at the same relative position."""
    display_count = len(text.split())
    if not words or display_count == 0:
        return []

    starts = []
    for i in range(display_count):
        tts_word = words[min(len(words) - 1, i * len(words) // display_count)]
        starts.append(max(tts_word["start"] - seg_start, 0.0))
    starts[0] = 0.0  # show the caption from the first frame of the segment

    frames = []
    for i, t_start in enumerate(starts):
        t_end = starts[i + 1] if i + 1 < display_count else duration
        if t_end > t_start:
            frames.append((i, t_start, min(t_end, duration)))
    return frames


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
    clip_path: Path, clip_duration: float, duration: float, resolution: tuple, caption_frames: list,
    transition_duration: float, preset: str, crf: int, out_path: Path,
):
    """`caption_frames` is [(png_path, t_start, t_end)]. A single frame covering
    the whole segment gives a static caption; many frames give word highlight."""
    w, h = resolution
    fade_dur = min(transition_duration, max(duration / 2 - 0.01, 0.01))
    fade_out_start = max(duration - fade_dur, 0)

    bg_filter = (
        f"crop=ih:ih:(iw-ih)/2:0,"
        f"scale={w}:{h},"
        f"fade=t=in:st=0:d={fade_dur:.3f},"
        f"fade=t=out:st={fade_out_start:.3f}:d={fade_dur:.3f}"
    )
    chain = [f"[0:v]{bg_filter}[v0]"]
    for i, (_, t_start, t_end) in enumerate(caption_frames):
        chain.append(
            f"[v{i}][{i + 1}:v]overlay=0:0:enable='between(t,{t_start:.3f},{t_end:.3f})'[v{i + 1}]"
        )
    filter_complex = ";".join(chain)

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

    caption_inputs = []
    for png_path, _, _ in caption_frames:
        caption_inputs += ["-i", str(png_path)]

    cmd = [
        "ffmpeg", "-y",
        *input_args,
        *caption_inputs,
        "-filter_complex", filter_complex,
        "-map", f"[v{len(caption_frames)}]",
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


def audio_duration(path: Path) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        check=True, capture_output=True, text=True,
    )
    return float(result.stdout.strip())


def mux_audio(video_path: Path, voice_path: Path, music_path, template: dict, out_path: Path):
    if music_path:
        total = audio_duration(voice_path)
        fade_in = template.get("music_fade_in", 1.5)
        fade_out = template.get("music_fade_out", 2.5)
        volume = template.get("music_volume", 0.3)
        cmd = [
            "ffmpeg", "-y",
            "-i", str(video_path), "-i", str(voice_path),
            "-stream_loop", "-1", "-i", str(music_path),  # loop short tracks to cover the video
            "-filter_complex",
            f"[2:a]atrim=0:{total:.3f},volume={volume},"
            f"afade=t=in:d={fade_in},afade=t=out:st={max(total - fade_out, 0):.3f}:d={fade_out}[music_low];"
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
    ts_by_seg = {t["segment_id"]: t for t in timestamps}

    # Optional (hybrid mode): which segments show a generated diagram instead of stock footage
    visuals_path = AUDIO_DIR / f"{name}_visuals.json"
    diagram_by_seg = {}
    if visuals_path.exists():
        diagram_by_seg = {
            v["segment_id"]: v["diagram"] for v in load_json(visuals_path) if v["mode"] == "diagram"
        }

    out_dir = OUTPUT_DIR / mode
    out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        segment_clip_paths = []

        for seg_id in sorted(durations.keys()):
            duration = durations[seg_id]
            if duration <= 0:
                print(
                    f"WARNING: segment {seg_id} has non-positive duration ({duration:.3f}s) - "
                    "skipping (likely caused by a word-count mismatch in tts.py - check its "
                    "warnings)",
                    file=sys.stderr,
                )
                continue

            ts = ts_by_seg[seg_id]
            text = text_by_seg.get(seg_id, "")
            seg_template = template

            clip_path = None
            clip_duration = 0
            if seg_id in diagram_by_seg:
                # Diagram clip is rendered per segment; its caption is smaller to leave room for the diagram.
                try:
                    clip_path = tmp / f"diagram_{seg_id}.mp4"
                    diagram_render.render_diagram_clip(
                        diagram_by_seg[seg_id], ts.get("words", []), ts["start"], duration,
                        resolution[0], template["font"], template["highlight_color"],
                        settings["preset"], settings["crf"], clip_path,
                    )
                    seg_template = {**template, "font_size": template.get("diagram_font_size", 62)}
                    clip_duration = 0  # forces the loop path in render_segment_clip: no seek into the clip
                except (ValueError, RuntimeError) as e:
                    print(f"WARNING: diagram for segment {seg_id} failed ({e}) - trying stock footage", file=sys.stderr)
                    clip_path = None

            if clip_path is None:
                if seg_id not in broll_by_seg:
                    print(f"WARNING: no B-roll for segment {seg_id} - skipping", file=sys.stderr)
                    continue
                clip_path = PROJECT_ROOT / broll_by_seg[seg_id]["local_path"]
                clip_duration = broll_by_seg[seg_id].get("clip_duration", 0)

            frames = []
            if template.get("caption_highlight", True):
                frames = build_caption_frames(text, ts.get("words", []), ts["start"], duration)
            caption_frames = []
            if frames:
                for n, (word_idx, t_start, t_end) in enumerate(frames):
                    png = tmp / f"caption_{seg_id}_{n}.png"
                    render_caption_png(text, seg_template, resolution, png, highlight_index=word_idx)
                    caption_frames.append((png, t_start, t_end))
            else:
                # No word timings (old timestamps file) or highlight turned off: static caption
                png = tmp / f"caption_{seg_id}.png"
                render_caption_png(text, seg_template, resolution, png)
                caption_frames.append((png, 0.0, duration))

            seg_out = tmp / f"segment_{seg_id}.mp4"
            render_segment_clip(
                clip_path, clip_duration, duration, resolution, caption_frames,
                template["transition_duration"], settings["preset"], settings["crf"], seg_out,
            )
            segment_clip_paths.append(seg_out)

        if not segment_clip_paths:
            raise RuntimeError("No segment clips were rendered - nothing to assemble")

        concatenated = tmp / "concatenated.mp4"
        concat_clips(segment_clip_paths, concatenated)

        music_path = find_music_track()
        out_path = out_dir / f"{name}.mp4"
        mux_audio(concatenated, voice_path, music_path, template, out_path)

    print(f"Wrote {mode} render to {out_path}")


if __name__ == "__main__":
    main()
