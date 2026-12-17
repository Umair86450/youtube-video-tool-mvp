"""Diagram clips: a diagram spec -> silent animated mp4 for one segment.

Used by assemble.py for segments tagged `diagram` in audio/*_visuals.json.
Each part of the diagram (a box, a bullet, a column point) appears when the
matching part of the sentence is spoken, using the word timings in
audio/*_timestamps.json. Without word timings the parts are spread evenly.

Diagram types (the `diagram` object in visuals.json):
  flow    {"type": "flow", "title": "", "items": [{"label": "", "sub": ""}]}   2-6 steps
  list    {"type": "list", "title": "", "items": [{"label": ""}]}              2-5 points
  compare {"type": "compare", "title": "",
           "left": {"title": "", "points": [""]}, "right": {...}}              2-4 points each
  card    {"type": "card", "title": "", "text": ""}                            definition or formula

Everything is drawn in a 1080-unit design space and scaled to the output size,
so draft (half size) and final (full size) look the same.
"""

import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FPS = 30
DESIGN = 1080  # design-space size; all coordinates below are in these units
REVEAL_SECONDS = 0.45
TAIL_SECONDS = 0.5  # clip is rendered a bit longer than the segment so it never needs looping

BG_TOP, BG_BOTTOM = (15, 23, 42), (30, 41, 59)
BOX_FILL = (30, 41, 59)
LINE = (56, 189, 248)
WHITE = (255, 255, 255)
GREY = (148, 163, 184)
DARK = (15, 23, 42)

LIMITS = {"flow": (2, 6), "list": (2, 5)}


# ---------- spec checking ----------

def _text(value, max_len: int) -> str:
    return str(value or "").strip()[:max_len]


def normalize_spec(spec: dict) -> dict:
    """Return a cleaned copy of a diagram spec, or raise ValueError if unusable."""
    if not isinstance(spec, dict):
        raise ValueError("diagram spec must be an object")
    kind = spec.get("type")
    title = _text(spec.get("title"), 40)

    if kind in ("flow", "list"):
        lo, hi = LIMITS[kind]
        raw = spec.get("items") or []
        items = []
        for it in raw[:hi]:
            if isinstance(it, str):
                it = {"label": it}
            label = _text(it.get("label"), 24)
            if label:
                items.append({"label": label, "sub": _text(it.get("sub"), 30)})
        if len(items) < lo:
            raise ValueError(f"{kind} needs at least {lo} items")
        return {"type": kind, "title": title, "items": items}

    if kind == "compare":
        sides = {}
        for side in ("left", "right"):
            s = spec.get(side) or {}
            points = [_text(p, 36) for p in (s.get("points") or [])[:4] if _text(p, 36)]
            if not points:
                raise ValueError(f"compare needs points on the {side} side")
            sides[side] = {"title": _text(s.get("title"), 20), "points": points}
        return {"type": "compare", "title": title, **sides}

    if kind == "card":
        text = _text(spec.get("text"), 160)
        if not text:
            raise ValueError("card needs text")
        return {"type": "card", "title": title, "text": text}

    raise ValueError(f"unknown diagram type: {kind!r}")


# ---------- drawing helpers ----------

def hex_to_rgb(value: str) -> tuple:
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def ease_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


def lerp(a, b, t):
    return a + (b - a) * t


class Style:
    """Fonts, colors and scale for one output resolution."""

    def __init__(self, size: int, bold_path: str, gold: tuple):
        self.size = size
        self.s = size / DESIGN
        self.bold_path = bold_path
        regular = Path(bold_path).with_name("Arial.ttf")
        self.regular_path = str(regular) if regular.exists() else bold_path
        self.gold = gold
        self._fonts = {}
        self.bg = self._make_background()

    def font(self, px: float, bold: bool = True) -> ImageFont.FreeTypeFont:
        key = (round(px * self.s), bold)
        if key not in self._fonts:
            self._fonts[key] = ImageFont.truetype(self.bold_path if bold else self.regular_path, key[0])
        return self._fonts[key]

    def fit(self, text: str, max_w: float, start: int, min_size: int = 22, bold: bool = True):
        """Largest font (design px) at which `text` fits within max_w design units."""
        d = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
        for px in range(start, min_size - 1, -2):
            f = self.font(px, bold)
            if d.textlength(text, font=f) <= max_w * self.s:
                return f
        return self.font(min_size, bold)

    def wrap(self, text: str, font, max_w: float) -> list:
        d = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
        lines, cur = [], ""
        for word in text.split():
            test = f"{cur} {word}".strip()
            if d.textlength(test, font=font) <= max_w * self.s or not cur:
                cur = test
            else:
                lines.append(cur)
                cur = word
        if cur:
            lines.append(cur)
        return lines

    def _make_background(self) -> Image.Image:
        bg = Image.new("RGB", (self.size, self.size))
        d = ImageDraw.Draw(bg)
        for y in range(self.size):
            t = y / self.size
            d.line([(0, y), (self.size, y)], fill=tuple(int(lerp(BG_TOP[i], BG_BOTTOM[i], t)) for i in range(3)))
        return bg.convert("RGBA")


def rect(st: Style, cx, cy, w, h, scale=1.0):
    """Design-space center box -> pixel box."""
    w, h = w * scale, h * scale
    return [(cx - w / 2) * st.s, (cy - h / 2) * st.s, (cx + w / 2) * st.s, (cy + h / 2) * st.s]


def draw_title(d, st: Style, title: str, t: float):
    if not title:
        return
    f = st.fit(title, 900, 54, 30)
    d.text((DESIGN / 2 * st.s, 90 * st.s), title, font=f, fill=(*WHITE, int(255 * ease_out(t / 0.6))), anchor="mm")


def badge(d, st: Style, x, y, r, text, color, alpha):
    d.ellipse([(x - r) * st.s, (y - r) * st.s, (x + r) * st.s, (y + r) * st.s], fill=(*color, alpha))
    d.text((x * st.s, y * st.s), text, font=st.font(r * 1.1), fill=(*DARK, alpha), anchor="mm")


# ---------- scenes: prepare() counts reveal units, draw() paints one frame ----------

def prepare(spec: dict, st: Style) -> dict:
    kind = spec["type"]
    scene = {"spec": spec, "kind": kind}
    if kind in ("flow", "list"):
        scene["units"] = len(spec["items"])
    elif kind == "compare":
        scene["units"] = 2 + len(spec["left"]["points"]) + len(spec["right"]["points"])
    else:
        scene["lines"] = st.wrap(spec["text"], st.font(58), 800)[:6]
        scene["units"] = len(scene["lines"])
    return scene


def progress(t: float, start: float) -> float:
    return (t - start) / REVEAL_SECONDS


def flow_layout(n: int):
    cols = n if n <= 3 else (2 if n == 4 else 3)
    xs = {1: [540], 2: [300, 780], 3: [190, 540, 890]}[cols]
    box_w = {1: 500, 2: 400, 3: 290}[cols]
    rows = 1 if n <= 3 else 2
    ys = [400] if rows == 1 else [290, 560]
    pos = []
    for i in range(n):
        row, col = divmod(i, cols)
        if row % 2:
            col = cols - 1 - col  # snake: second row runs right to left
        pos.append((xs[col], ys[row]))
    return pos, box_w, 190


def draw_flow(d, st, scene, t, times):
    items = scene["spec"]["items"]
    pos, bw, bh = flow_layout(len(items))
    latest = max([i for i, ts in enumerate(times) if t >= ts], default=-1)

    for i in range(len(items) - 1):  # arrows first so boxes sit on top
        p = progress(t, times[i + 1] - 0.15) * (REVEAL_SECONDS / 0.4)  # arrow draws in 0.4s
        if p <= 0:
            continue
        (x1, y1), (x2, y2) = pos[i], pos[i + 1]
        gap = 14
        if y1 == y2:
            sign = 1 if x2 > x1 else -1
            a, b = (x1 + sign * (bw / 2 + gap), y1), (x2 - sign * (bw / 2 + gap), y2)
        else:
            a, b = (x1, y1 + bh / 2 + gap), (x2, y2 - bh / 2 - gap)
        e = ease_out(p)
        ex, ey = lerp(a[0], b[0], e), lerp(a[1], b[1], e)
        d.line([(a[0] * st.s, a[1] * st.s), (ex * st.s, ey * st.s)], fill=(*LINE, 255), width=max(int(6 * st.s), 2))
        if p >= 1:
            dx, dy = b[0] - a[0], b[1] - a[1]
            n = (dx * dx + dy * dy) ** 0.5
            ux, uy, px, py = dx / n, dy / n, -dy / n, dx / n
            pts = [(b[0], b[1]), (b[0] - 22 * ux + 12 * px, b[1] - 22 * uy + 12 * py), (b[0] - 22 * ux - 12 * px, b[1] - 22 * uy - 12 * py)]
            d.polygon([(x * st.s, y * st.s) for x, y in pts], fill=(*LINE, 255))

    for i, it in enumerate(items):
        p = progress(t, times[i])
        if p <= 0:
            continue
        cx, cy = pos[i]
        alpha = int(255 * ease_out(p))
        active = i == latest
        color = st.gold if active else LINE
        d.rounded_rectangle(rect(st, cx, cy, bw, bh, lerp(0.8, 1, ease_out(p))), radius=28 * st.s,
                            fill=(*BOX_FILL, alpha), outline=(*color, alpha), width=max(int((6 if active else 4) * st.s), 2))
        badge(d, st, cx - bw / 2 + 36, cy - bh / 2 + 36, 26, str(i + 1), color, alpha)
        d.text((cx * st.s, (cy - 8) * st.s), it["label"], font=st.fit(it["label"], bw - 40, 46, 26),
               fill=(*(st.gold if active else WHITE), alpha), anchor="mm")
        if it["sub"]:
            d.text((cx * st.s, (cy + 45) * st.s), it["sub"], font=st.fit(it["sub"], bw - 40, 28, 18, bold=False),
                   fill=(*GREY, alpha), anchor="mm")


def draw_list(d, st, scene, t, times):
    items = scene["spec"]["items"]
    latest = max([i for i, ts in enumerate(times) if t >= ts], default=-1)
    h, gap, top = 92, 18, 190
    for i, it in enumerate(items):
        p = progress(t, times[i])
        if p <= 0:
            continue
        e = ease_out(p)
        alpha = int(255 * e)
        cy = top + i * (h + gap) + h / 2
        cx = 540 + (1 - e) * -60  # slides in from the left
        active = i == latest
        color = st.gold if active else LINE
        d.rounded_rectangle(rect(st, cx, cy, 880, h), radius=22 * st.s, fill=(*BOX_FILL, alpha),
                            outline=(*color, alpha), width=max(int((5 if active else 3) * st.s), 2))
        badge(d, st, cx - 440 + 56, cy, 28, str(i + 1), color, alpha)
        d.text(((cx - 440 + 110) * st.s, cy * st.s), it["label"], font=st.fit(it["label"], 720, 42, 24),
               fill=(*(st.gold if active else WHITE), alpha), anchor="lm")


def draw_compare(d, st, scene, t, times):
    spec = scene["spec"]
    left, right = spec["left"], spec["right"]
    nl = len(left["points"])
    # reveal order: left title, left points, right title, right points
    units = [("L", None)] + [("L", i) for i in range(nl)] + [("R", None)] + [("R", i) for i in range(len(right["points"]))]
    cols = {"L": (300, left, LINE), "R": (780, right, st.gold)}
    for side, (cx, data, color) in cols.items():
        d.rounded_rectangle(rect(st, cx, 440, 440, 520), radius=26 * st.s, outline=(*color, 90), width=max(int(3 * st.s), 2))

    for k, (side, idx) in enumerate(units):
        p = progress(t, times[k])
        if p <= 0:
            continue
        e = ease_out(p)
        alpha = int(255 * e)
        cx, data, color = cols[side]
        if idx is None:
            d.rounded_rectangle(rect(st, cx, 240, 440, 80), radius=26 * st.s, fill=(*color, alpha))
            d.text((cx * st.s, 240 * st.s), data["title"] or ("A" if side == "L" else "B"),
                   font=st.fit(data["title"] or "A", 400, 40, 24), fill=(*DARK, alpha), anchor="mm")
        else:
            cy = 330 + idx * 100 + (1 - e) * 20
            f = st.font(30, bold=False)
            lines = st.wrap(data["points"][idx], f, 380)[:2]
            d.ellipse([(cx - 195) * st.s, (cy - 7) * st.s, (cx - 181) * st.s, (cy + 7) * st.s], fill=(*color, alpha))
            for li, line in enumerate(lines):
                d.text(((cx - 165) * st.s, (cy + (li - (len(lines) - 1) / 2) * 36) * st.s), line, font=f,
                       fill=(*WHITE, alpha), anchor="lm")


def draw_card(d, st, scene, t, times):
    spec = scene["spec"]
    p0 = ease_out(t / 0.5)
    d.rounded_rectangle(rect(st, 540, 430, 900, 500, lerp(0.92, 1, p0)), radius=34 * st.s,
                        fill=(*BOX_FILL, int(255 * p0)), outline=(*st.gold, int(255 * p0)), width=max(int(5 * st.s), 2))
    # the heading above the card already shows the title, so the card holds only the text
    lines = scene["lines"]
    line_h = 74
    top = 430 - (len(lines) - 1) * line_h / 2
    for i, line in enumerate(lines):
        p = progress(t, times[i])
        if p <= 0:
            continue
        e = ease_out(p)
        d.text((540 * st.s, (top + i * line_h + (1 - e) * 16) * st.s), line, font=st.font(58),
               fill=(*WHITE, int(255 * e)), anchor="mm")


DRAWERS = {"flow": draw_flow, "list": draw_list, "compare": draw_compare, "card": draw_card}


# ---------- timing and clip rendering ----------

def reveal_times(units: int, words: list, seg_start: float, duration: float) -> list:
    """When each part appears (seconds from segment start), tied to spoken words."""
    if words:
        w = len(words)
        times = [max(words[min(w - 1, k * w // units)]["start"] - seg_start, 0.0) for k in range(units)]
    else:
        times = [duration * 0.8 * k / units for k in range(units)]
    times[0] = min(max(times[0], 0.2), 0.6)
    latest_allowed = max(duration - 0.6, 0.3)
    for k in range(units):
        times[k] = min(times[k], latest_allowed)
        if k:
            times[k] = max(times[k], times[k - 1])
    return times


def render_diagram_clip(
    spec: dict, words: list, seg_start: float, duration: float, size: int,
    bold_font: str, gold_hex: str, preset: str, crf: int, out_path: Path,
):
    """Render one segment's diagram as a silent square mp4 (size x size)."""
    spec = normalize_spec(spec)
    st = Style(size, bold_font, hex_to_rgb(gold_hex))
    scene = prepare(spec, st)
    times = reveal_times(scene["units"], words, seg_start, duration)
    draw = DRAWERS[spec["type"]]

    frames = int((duration + TAIL_SECONDS) * FPS) + 1
    proc = subprocess.Popen(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{size}x{size}", "-r", str(FPS), "-i", "-",
            "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
            str(out_path),
        ],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    assert proc.stdin is not None
    try:
        for n in range(frames):
            t = n / FPS
            layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            d = ImageDraw.Draw(layer)
            draw_title(d, st, spec["title"], t)
            draw(d, st, scene, t, times)
            proc.stdin.write(Image.alpha_composite(st.bg, layer).convert("RGB").tobytes())
    finally:
        proc.stdin.close()
        err = proc.stderr.read().decode() if proc.stderr else ""
        proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed while rendering diagram: {err[-400:]}")
