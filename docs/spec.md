# Spec: LinkedIn / Social Media Video Tool — Local MVP

**Related:** [architecture.md](./architecture.md)
**Status:** Ready to build
**Scope:** Single-machine, single-channel, single-template MVP — proof of concept for B-roll matching + voice sync accuracy, targeting short-form vertical/square posts for LinkedIn and similar social platforms.

---

## 1. Goal

Ek local CLI/script-based pipeline banani hai jo ek text script input le kar automatically ek **short (30 sec – 3 min), square/vertical** draft video banaye — matching B-roll, synced captions/highlights, background music ke saath — aur ek local review step ke baad final video render kare, LinkedIn/social feed posting ke liye ready.

**Success criteria (MVP ke liye):**
- 30 sec – 2 minute test video end-to-end pipeline se successfully bane (crash na ho)
- B-roll matching manually review kar ke "reasonably relevant" laga (subjective check, target ~60-70% clips acceptable bina swap ke)
- Voice/caption timing visibly off na ho (drift < 0.5 sec)
- Captions mobile feed pe (muted autoplay) bhi readable hon — bold/large text hona chahiye

## 2. Non-Goals (MVP se bahar)

- Multi-channel presets/database
- Web-based multi-user dashboard
- Cloud deployment/hosting
- Paid stock footage/music integration
- Long-form video (10+ min) — this project targets short social-post length
- Automatic posting to LinkedIn/any platform (manual upload after review, for MVP)

---

## 3. Pipeline Modules

### 3.1 `pipeline/segment.py` — Script Segmentation

**Input:** Plain text script file (`scripts/*.txt`)

**Process:**
1. Read script file
2. Call Claude Code CLI: `claude -p --output-format json "..."` — prompt asks to split script into ~5 second spoken segments, batching all segments into a single call (not one call per segment, to reduce subprocess overhead)
3. Parse JSON response

**Output schema** (`audio/<name>_segments.json`):
```json
[
  {
    "id": 0,
    "text": "In 1943, the German army faced their worst winter yet.",
    "keywords": ["winter war", "german army", "snow", "1943"]
  }
]
```

### 3.2 `pipeline/tts.py` — Voiceover + Timestamps

**Input:** Full script text (concatenated from segments)

**Process:**
1. Call Edge-TTS (Python `edge-tts` package) to generate audio
2. Capture word-boundary events (Edge-TTS provides these natively via `communicate.stream()`)
3. Map word-level timestamps back onto each segment from 3.1 (segment start/end time = first/last word's timestamp within that segment's text)

**Output:**
- `audio/<name>.mp3` — full voiceover
- `audio/<name>_timestamps.json`:
```json
[
  { "segment_id": 0, "start": 0.0, "end": 5.8,
    "words": [ { "text": "In", "start": 0.0, "end": 0.2 } ] }
]
```
`words` is optional. It drives word-by-word caption highlight in `assemble.py`.

### 3.3 `pipeline/broll_match.py` — B-roll Matching

**Input:** Segments (3.1) with keywords

**Process:**
1. For each segment, call Pexels API (`/videos/search?query=<keyword>`) once per keyword (up to the segment's first 3 keywords, not just the first one) — merge results deduped by clip id, capped at 15 total candidates. Searching only the first keyword missed clips that a different keyword for the same segment would have surfaced.
2. Filter out any candidate with no file meeting `MIN_DIMENSION` (matches `templates/default.json`'s render resolution) *before* ranking — a clip that would need upscaling should never be a rankable option, regardless of relevance.
3. Call Claude Code CLI once per segment (batched across all segments in one call) with segment text + candidate clip descriptions/tags → ask it to return best-match index as JSON
4. Download selected clip to `footage_cache/` (skip if already cached — dedupe by Pexels clip ID + resolution)
5. Track which clip IDs have been used in this project (`footage_cache/usage_log.json`) to reduce repeats across future runs

**Output** (`audio/<name>_broll.json`):
```json
[
  { "segment_id": 0, "clip_id": "857195", "local_path": "footage_cache/857195.mp4", "clip_duration": 12 }
]
```
`clip_duration` (Pexels' reported source length, seconds) lets `assemble.py` skip past a clip's static/empty opening instead of always starting playback at t=0 — see 3.5.

### 3.4 `templates/default.json` — Style Template (single, hardcoded for MVP)

```json
{
  "aspect_ratio": "1:1",
  "width": 1440,
  "height": 1440,
  "font": "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
  "font_size": 85,
  "text_color": "#FFFFFF",
  "highlight_color": "#FFD700",
  "transition": "fade",
  "transition_duration": 0.3,
  "caption_position": "center-bottom-safe-zone"
}
```

- `font` is a real filesystem path, not a family name — captions are rendered as Pillow-generated PNG overlays, not via ffmpeg's `drawtext` (this machine's ffmpeg build has no libfreetype/drawtext support; `ImageFont.truetype()` needs an actual `.ttf` path).
- `aspect_ratio: "1:1"` (1440×1440) is the MVP default — works across LinkedIn, Instagram, and X without cropping. `"4:5"` is the alternative if testing shows it performs better in the LinkedIn feed specifically. Bumped from an initial 1080×1080 default after the first render looked noticeably softer than expected — `broll_match.py`'s `MIN_DIMENSION` was raised to match, so source clips are fetched at high enough resolution to support this without upscaling.
- `font_size: 85` is deliberately large — LinkedIn video is watched muted-autoplay on mobile far more often than with sound, so captions carry the message and must be readable at small scroll-by size. This replaces the old `lower_third_position` field — short-form social captions read better centered in a safe zone than as a lower-third, which is a broadcast/long-form convention.

### 3.5 `pipeline/assemble.py` — Video Assembly

**Input:** Segments + timestamps + B-roll paths + template + voiceover audio + one music track (manually placed in `templates/music/`)

**Process:**
1. For each segment, pick a start offset into its B-roll clip (up to 15% of the clip's own length or 2 seconds, whichever is smaller, and never so far that less than the segment's needed duration remains) rather than always starting at t=0 - many stock clips open on a static/empty establishing shot before the actual subject enters frame, and a short segment starting at t=0 could show nothing but that dead intro for its entire duration. Falls back to looping from t=0 if the clip isn't longer than what's needed.
2. Build FFmpeg filter graph: crop/scale each B-roll clip to the template's `aspect_ratio` (source clips from Pexels are usually 16:9 — center-crop to 1:1 or 4:5, don't letterbox), concatenate clips per segment duration, overlay voiceover audio, overlay text (segment keyword or caption) synced to timestamps at `font_size` from the template, apply transition between segments, mix background music at reduced volume (audio ducking under voiceover)
3. Render **draft** at half-resolution of the template (720×720 at the current 1440 default) for speed → `output/draft/<name>.mp4`
4. On approval, re-render at **final** resolution (per `templates/default.json`'s `width`/`height`, currently 1440×1440) → `output/final/<name>.mp4`

### 3.5b `pipeline/plan_visuals.py` + `pipeline/diagram_render.py` — Diagram segments (optional)

**Input:** `audio/<name>_segments.json`, `VIDEO_MODE` (`.env` or `--mode`): `tech`, `exam` or `hybrid` (default)

**Process:** one Claude CLI call tags every segment `stock` or `diagram` and writes a short diagram spec for diagram segments. A bad spec falls back to `stock`. `broll_match.py` then skips diagram segments, and `assemble.py` renders each diagram as a clip whose parts appear on the spoken words (word timings from 3.2).

**Output** (`audio/<name>_visuals.json`):
```json
[
  { "segment_id": 0, "mode": "stock" },
  { "segment_id": 1, "mode": "diagram",
    "diagram": { "type": "flow", "title": "How OCR works", "items": [ { "label": "Photo", "sub": "Capture" } ] } }
]
```
Diagram types: `flow` (2-6 items), `list` (2-5), `compare` (`left`/`right` with `points`), `card` (`text`). If the file does not exist the pipeline is stock-only, as before.

### 3.6 `pipeline/review_ui.py` — Review Interface

**Input:** Draft video + segments/broll JSON

**Process (Streamlit app):**
- Display draft video player
- List each segment with its selected clip thumbnail + text
- Allow user to trigger a re-match for a specific segment (re-runs 3.3 for that segment only) or manually swap in a different Pexels result
- "Approve & Render Final" button triggers 3.5's final render step

---

## 4. Data Flow Summary

```
scripts/*.txt
   → segment.py → audio/*_segments.json
   → tts.py → audio/*.mp3, audio/*_timestamps.json
   → broll_match.py → audio/*_broll.json, footage_cache/*.mp4
   → assemble.py → output/draft/*.mp4
   → review_ui.py (human) → approve/adjust
   → assemble.py (final mode) → output/final/*.mp4
```

## 5. Dependencies

Managed via **uv** (project already initialized — `pyproject.toml` + `.venv` exist):

- Python 3.11 (pinned in `.python-version`)
- `edge-tts`, `requests`, `streamlit`, `python-dotenv` — installed via `uv add <pkg>`, run any pipeline script with `uv run python pipeline/<script>.py`
- `ffmpeg` (system binary, already installed at `/usr/local/bin/ffmpeg` — not a Python dependency, so it's not in `pyproject.toml`)
- Claude Code CLI (already installed, authenticated)
- Pexels API key (free signup at pexels.com/api — separate from Claude/DeepSeek keys)

To add a new dependency later: `uv add <package>`. To run any script: `uv run python pipeline/<script>.py` (no manual venv activation needed).

## 6. Environment Variables (`.env`, not committed)

`VIDEO_MODE` (optional): `tech`, `exam` or `hybrid`. Used by `plan_visuals.py`.

Copy `.env.example` to `.env` and fill in the real key:

```
PEXELS_API_KEY=
```

*(No LLM API key needed — Claude Code CLI uses existing `claude auth login` session)*

## 7. Open Questions / Decisions Needed Before Building

- [ ] Confirm Claude Code CLI auth mode (subscription vs `--console`) — affects whether segmentation/matching calls have a per-call cost
- [ ] Pick one test script (2–5 min) to build against first
- [ ] Source one royalty-free background music track manually for `templates/music/`
