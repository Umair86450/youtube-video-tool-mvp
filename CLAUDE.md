# CLAUDE.md

This file gives Claude Code context when working in this repository.

## Project

Local, low-cost MVP for a **LinkedIn / social-media** video automation pipeline: script → matched B-roll → synced voiceover → draft video → human review → final render. Target output is a **short-form vertical/square post video (30 sec – 3 min)**, not long-form YouTube content. Single machine, single channel, single style template — this is a proof of concept to validate B-roll matching accuracy and voice-sync quality before scaling to more platforms/volume.

Full requirements: [docs/spec.md](docs/spec.md)
Architecture and tool choices: [docs/architecture.md](docs/architecture.md)

## Status

All 5 pipeline modules are implemented and verified end-to-end (see Running below).

## Build Order

Implement in this order (each depends on the previous producing its output file):

1. `pipeline/segment.py` — script → segments JSON (calls Claude Code CLI itself via subprocess for segmentation)
2. `pipeline/tts.py` — segments → voiceover audio + timestamps (Edge-TTS)
3. `pipeline/broll_match.py` — segments → matched clips (Pexels + Claude Code CLI ranking)
4. `pipeline/assemble.py` — everything → draft/final video (FFmpeg)
5. `pipeline/review_ui.py` — Streamlit review app wiring 1–4 together

Optional hybrid layer (branch `feature/diagram-hybrid`): `pipeline/plan_visuals.py` tags each segment `stock` or `diagram` into `audio/*_visuals.json` (style from `VIDEO_MODE` in `.env`: tech, exam, hybrid), `pipeline/diagram_render.py` draws diagram clips, and `assemble.py` / `broll_match.py` read `*_visuals.json` only if it exists. Without it the pipeline behaves exactly as before.

## Key Conventions

- **LLM calls go through the Claude Code CLI**, not a direct API SDK: `subprocess.run(["claude", "-p", "--output-format", "json", prompt], capture_output=True, text=True)`. Do not add `anthropic`/`openai` SDK dependencies for this — the CLI is the LLM interface for this project.
- Batch LLM prompts across multiple segments in one call where possible (one `claude -p` call per script, not per segment) — CLI subprocess spawn has overhead. Less critical at this project's scale (a 30 sec–3 min post is typically 6–35 segments), but still cheaper to batch than not.
- Output video is **square (1:1) or vertical (4:5)**, not widescreen 16:9 — this affects FFmpeg `scale` dimensions in `assemble.py` and font sizing in `templates/default.json` (mobile feed viewing needs larger text than a 16:9 desktop video would).
- All intermediate artifacts (`audio/*_segments.json`, `audio/*_timestamps.json`, `audio/*_broll.json`) are plain JSON files on disk — no database. Keep it that way for the MVP.
- `footage_cache/usage_log.json` tracks which Pexels clip IDs have been used, to avoid repeats across runs — check and update it whenever `broll_match.py` selects a clip.
- Style values (fonts, colors, transitions) live in `templates/default.json` — never hardcode them in `assemble.py`.
- Draft renders are half-resolution (fast iteration); final renders are full resolution per `templates/default.json` (currently 1440x1440 — bumped from an initial 1080x1080 after the first render looked too soft). Keep these as two distinct FFmpeg invocations in `assemble.py`, not one function with a quality flag buried deep in filter logic. `broll_match.py`'s `MIN_DIMENSION` must stay >= the template's width/height or final renders will upscale and look soft again.

## Environment

- Dependencies are managed with **uv** — `pyproject.toml` and `.venv` already exist. Add a new dependency with `uv add <package>`, never `pip install` directly.
- Requires system `ffmpeg` (already installed, on PATH), Python 3.11 (pinned in `.python-version`), and an authenticated `claude` CLI session (`claude auth status` to check).
- `PEXELS_API_KEY` goes in a local `.env` (copy from `.env.example`, not committed) — this is the only external API key this project needs.

## Running

All 5 pipeline modules are built and verified end-to-end. Preferred interface is the `Makefile` (wraps the same `uv run` commands, defaults `NAME=topic1`, override with `NAME=<name>`):

```bash
make segment NAME=topic1   # scripts/topic1.txt -> audio/topic1_segments.json
make tts NAME=topic1       # -> audio/topic1.mp3, audio/topic1_timestamps.json
make broll NAME=topic1     # -> audio/topic1_broll.json, footage_cache/*.mp4
make draft NAME=topic1     # -> output/draft/topic1.mp4
make review NAME=topic1    # opens the Streamlit review UI in a browser
make final NAME=topic1     # -> output/final/topic1.mp4 (also triggered from the review UI)
make pipeline NAME=topic1  # runs segment -> tts -> broll -> draft in sequence
make hybrid NAME=topic1    # segment -> tts -> visuals -> broll -> draft (stock + diagrams, MODE=tech|exam|hybrid)
make clean NAME=topic1     # removes topic1's generated audio/output files (keeps footage_cache)
```

Equivalent raw commands (what the Makefile calls) if working outside `make`:

```bash
uv run python pipeline/segment.py scripts/topic1.txt
uv run python pipeline/tts.py topic1
uv run python pipeline/broll_match.py topic1
uv run python pipeline/assemble.py topic1 --mode draft
uv run streamlit run pipeline/review_ui.py -- topic1
```
