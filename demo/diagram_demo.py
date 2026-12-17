"""Demo: animated diagram video (not part of the main pipeline yet).

Shows the idea of using a generated diagram as B-roll for abstract topics.
Voiceover (Edge-TTS) drives the timing: each box appears when its trigger word is
spoken. Captions, word highlight and music reuse pipeline/assemble.py.

Run: uv run python demo/diagram_demo.py
Output: output/demo/ocr_diagram_demo.mp4
"""

import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import edge_tts
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))
import assemble  # noqa: E402  (reuses caption drawing and music mixing)

SIZE = 1080
FPS = 30
VOICE = "en-US-GuyNeural"
BOLD = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
REGULAR = "/System/Library/Fonts/Supplemental/Arial.ttf"

NARRATION = (
    "Let us see how your phone reads a receipt, step by step. "
    "First, you take a photo. "
    "Second, it cleans the image. "
    "Third, it finds where the text is. "
    "Fourth, it reads every letter. "
    "Fifth, it fixes mistakes using language rules. "
    "And finally, you get clean text you can copy. "
    "All of this happens in under a second."
)

# (trigger word spoken in the narration, number, title, small label)
NODES = [
    ("photo", "1", "Photo", "Capture the receipt"),
    ("cleans", "2", "Clean", "Fix light and tilt"),
    ("finds", "3", "Detect", "Find the text areas"),
    ("reads", "4", "Read", "Letter by letter"),
    ("fixes", "5", "Fix", "Use language rules"),
    ("copy", "6", "Text", "Copy and paste"),
]

# Snake layout: row 1 left to right, row 2 right to left.
XS = [190, 540, 890]
POSITIONS = [(XS[0], 280), (XS[1], 280), (XS[2], 280), (XS[2], 550), (XS[1], 550), (XS[0], 550)]
BOX_W, BOX_H = 290, 190

BG_TOP, BG_BOTTOM = (15, 23, 42), (30, 41, 59)
BOX_FILL = (30, 41, 59)
LINE = (56, 189, 248)
GOLD = (255, 215, 0)
WHITE = (255, 255, 255)
GREY = (148, 163, 184)


def normalize(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


async def synthesize(out_mp3: Path) -> list:
    comm = edge_tts.Communicate(NARRATION, VOICE, boundary="WordBoundary")
    words = []
    with open(out_mp3, "wb") as f:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                words.append(
                    {
                        "text": chunk["text"],
                        "start": chunk["offset"] / 1e7,
                        "end": (chunk["offset"] + chunk["duration"]) / 1e7,
                    }
                )
    return words


def trigger_times(words: list) -> list:
    """Time each node's trigger word is spoken, searching forward in order."""
    times, cursor = [], 0
    for trigger, *_ in NODES:
        for i in range(cursor, len(words)):
            if normalize(words[i]["text"]) == trigger:
                times.append(words[i]["start"])
                cursor = i + 1
                break
        else:
            raise RuntimeError(f"Trigger word '{trigger}' not found in the voiceover")
    return times


def caption_chunks(max_words: int = 9) -> list:
    """Split narration into short caption chunks; returns [(first_word_idx, text)]."""
    chunks, idx = [], 0
    for sentence in NARRATION.replace(". ", ".|").split("|"):
        words = sentence.split()
        parts = max(1, -(-len(words) // max_words))
        size = -(-len(words) // parts)
        for p in range(parts):
            part = words[p * size:(p + 1) * size]
            chunks.append((idx, " ".join(part)))
            idx += len(part)
    return chunks


def lerp(a, b, t):
    return a + (b - a) * t


def ease_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


def make_background() -> Image.Image:
    bg = Image.new("RGB", (SIZE, SIZE))
    d = ImageDraw.Draw(bg)
    for y in range(SIZE):
        t = y / SIZE
        d.line([(0, y), (SIZE, y)], fill=tuple(int(lerp(BG_TOP[i], BG_BOTTOM[i], t)) for i in range(3)))
    return bg.convert("RGBA")


def draw_node(d: ImageDraw.ImageDraw, idx: int, progress: float, active: bool, fonts: dict):
    if progress <= 0:
        return
    cx, cy = POSITIONS[idx]
    scale = lerp(0.8, 1.0, ease_out(progress))
    alpha = int(255 * ease_out(progress))
    w, h = BOX_W * scale, BOX_H * scale
    box = [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2]
    border = GOLD if active else LINE
    d.rounded_rectangle(box, radius=28, fill=(*BOX_FILL, alpha), outline=(*border, alpha), width=6 if active else 4)

    # number badge
    bx, by, br = box[0] + 8, box[1] + 8, 26 * scale
    d.ellipse([bx, by, bx + 2 * br, by + 2 * br], fill=(*border, alpha))
    d.text((bx + br, by + br), NODES[idx][1], font=fonts["badge"], fill=(15, 23, 42, alpha), anchor="mm")

    d.text((cx, cy - 8), NODES[idx][2], font=fonts["title"], fill=(*(GOLD if active else WHITE), alpha), anchor="mm")
    d.text((cx, cy + 45), NODES[idx][3], font=fonts["label"], fill=(*GREY, alpha), anchor="mm")


def arrow_points(i: int):
    """Line from node i to node i+1, edge to edge."""
    (x1, y1), (x2, y2) = POSITIONS[i], POSITIONS[i + 1]
    gap = 14
    if y1 == y2:  # horizontal
        sign = 1 if x2 > x1 else -1
        return (x1 + sign * (BOX_W / 2 + gap), y1), (x2 - sign * (BOX_W / 2 + gap), y2)
    return (x1, y1 + BOX_H / 2 + gap), (x2, y2 - BOX_H / 2 - gap)  # vertical, down


def draw_arrow(d: ImageDraw.ImageDraw, i: int, progress: float):
    if progress <= 0:
        return
    (ax, ay), (bx, by) = arrow_points(i)
    p = ease_out(progress)
    ex, ey = lerp(ax, bx, p), lerp(ay, by, p)
    d.line([(ax, ay), (ex, ey)], fill=(*LINE, 255), width=6)
    if progress >= 1:
        dx, dy = (bx - ax), (by - ay)
        norm = (dx ** 2 + dy ** 2) ** 0.5
        ux, uy = dx / norm, dy / norm
        px, py = -uy, ux
        d.polygon(
            [(bx, by), (bx - 22 * ux + 12 * px, by - 22 * uy + 12 * py), (bx - 22 * ux - 12 * px, by - 22 * uy - 12 * py)],
            fill=(*LINE, 255),
        )


def main():
    out_dir = ROOT / "output" / "demo"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "ocr_diagram_demo.mp4"

    template = json.loads((ROOT / "templates" / "default.json").read_text(encoding="utf-8"))
    template["font"] = assemble.resolve_font(template)
    template["font_size"] = 80  # smaller than the main template: the diagram needs room
    template["width"] = template["height"] = SIZE * 4 // 3  # so caption scale = 0.75 at 1080

    fonts = {
        "title": ImageFont.truetype(BOLD, 46),
        "label": ImageFont.truetype(REGULAR, 26),
        "badge": ImageFont.truetype(BOLD, 28),
        "heading": ImageFont.truetype(BOLD, 52),
    }

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        voice = tmp / "voice.mp3"
        words = asyncio.run(synthesize(voice))
        voice_len = assemble.audio_duration(voice)
        total = voice_len + 1.0
        triggers = trigger_times(words)
        print(f"Voiceover {voice_len:.1f}s, node triggers at {[round(t, 1) for t in triggers]}")

        # Caption images: one per (chunk, highlighted word), made once and reused.
        chunks = caption_chunks()
        n_words = len(words)
        total_display = len(NARRATION.split())
        caption_cache = {}

        def caption_for(t: float):
            # word being spoken now (display word index via proportional mapping)
            spoken = max([i for i, w in enumerate(words) if w["start"] <= t], default=-1)
            if spoken < 0:
                return None
            disp = min(total_display - 1, spoken * total_display // n_words)
            ci = max(i for i, (first, _) in enumerate(chunks) if first <= disp)
            first, text = chunks[ci]
            key = (ci, disp - first)
            if key not in caption_cache:
                png = tmp / f"cap_{ci}_{disp - first}.png"
                assemble.render_caption_png(text, template, (SIZE, SIZE), png, highlight_index=disp - first)
                caption_cache[key] = Image.open(png).convert("RGBA")
            return caption_cache[key]

        bg = make_background()
        frames = int(total * FPS)

        ffmpeg = subprocess.Popen(
            [
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{SIZE}x{SIZE}", "-r", str(FPS), "-i", "-",
                "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
                str(tmp / "video.mp4"),
            ],
            stdin=subprocess.PIPE,
        )

        for n in range(frames):
            t = n / FPS
            layer = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
            d = ImageDraw.Draw(layer)

            head_p = ease_out(t / 0.6)
            d.text((SIZE / 2, 90), "How OCR works", font=fonts["heading"],
                   fill=(*WHITE, int(255 * head_p)), anchor="mm")

            latest = max([i for i, tt in enumerate(triggers) if t >= tt], default=-1)
            for i in range(len(NODES) - 1):
                draw_arrow(d, i, (t - (triggers[i + 1] - 0.15)) / 0.4)
            for i in range(len(NODES)):
                draw_node(d, i, (t - triggers[i]) / 0.45, active=(i == latest), fonts=fonts)

            frame = Image.alpha_composite(bg, layer)
            cap = caption_for(t)
            if cap is not None and t < voice_len + 0.3:
                frame = Image.alpha_composite(frame, cap)
            ffmpeg.stdin.write(frame.convert("RGB").tobytes())

        ffmpeg.stdin.close()
        ffmpeg.wait()

        assemble.mux_audio(tmp / "video.mp4", voice, assemble.find_music_track(), template, out_path)

    print(f"Wrote {out_path}")


if __name__ == "__main__":
    main()
