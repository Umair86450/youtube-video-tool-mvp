# Social Media Video Tool (Local MVP)

Turn a plain text script into a short social media video with matching stock footage (or animated diagrams), an AI voiceover, word-by-word captions and background music.

You write the script. The tool does the rest:

1. Splits the script into short parts.
2. Creates a voiceover.
3. Finds matching B-roll clips from Pexels, or draws an animated diagram for segments that stock footage can't explain (optional, see [Diagram mode](#diagram-mode-tech-and-exam-videos)).
4. Builds a draft video with highlighted captions and background music.
5. Lets you review and swap clips in a browser.
6. Renders the final video.

---

## Scope

**What this project is**

- A local proof of concept that runs on one machine.
- Made for short **square (1:1)** videos, 30 seconds to 3 minutes, for LinkedIn and similar feeds.
- One style template, one voice, one channel.
- Main goal: test how good the B-roll matching is and how well the voice and captions stay in sync.

**What this project is not (out of scope for the MVP)**

- No long videos (10+ minutes).
- No auto posting to LinkedIn or any other platform. You upload the final video yourself.
- No cloud hosting, no multi-user dashboard, no database.
- No paid stock footage or paid music.
- No multiple channel presets or styles.

---

## How it works

The pipeline has 5 steps. Each step reads the files made by the step before it and writes plain JSON or media files to disk.

| Step | File | Input | Output | What it does |
|---|---|---|---|---|
| 1. Segment | `pipeline/segment.py` | `scripts/<name>.txt` | `audio/<name>_segments.json` | Claude splits the script into parts of about 5 seconds each and writes 2 to 4 visual search keywords for each part (for example "person typing on laptop"). |
| 2. Voiceover | `pipeline/tts.py` | segments JSON | `audio/<name>.mp3`, `audio/<name>_timestamps.json` | Edge-TTS reads the full script aloud and returns the exact time of each spoken word. The tool maps those words back to the script to get the start and end time of each segment. |
| 3a. Visuals (optional) | `pipeline/plan_visuals.py` | segments JSON | `audio/<name>_visuals.json` | Claude tags each segment `stock` or `diagram` and writes a short diagram spec for diagram segments. Style comes from `VIDEO_MODE`. Only runs with `make visuals` or `make hybrid`. |
| 3. B-roll match | `pipeline/broll_match.py` | segments JSON | `audio/<name>_broll.json`, `footage_cache/*.mp4` | Searches Pexels with each segment's keywords, then Claude picks the best clip for each segment. Clips are downloaded and cached. Segments tagged `diagram` are skipped. |
| 4. Assemble | `pipeline/assemble.py` | all of the above + `templates/default.json` | `output/draft/<name>.mp4` or `output/final/<name>.mp4` | FFmpeg crops each clip to square, adds captions and fades, joins all clips and adds the voiceover (plus music if present). Diagram segments are drawn by `pipeline/diagram_render.py`. |
| 5. Review | `pipeline/review_ui.py` | all of the above | final video | A Streamlit page in the browser. Watch the draft, swap any clip you don't like, then click "Approve & Render Final". |

### Draft vs final render

| Mode | Resolution | Speed | Use |
|---|---|---|---|
| Draft | Half size (720 x 720) | Fast | Quick check while reviewing |
| Final | Full size (1440 x 1440) | Slow, high quality | Video you post |

### Voice and caption sync

- The word being spoken is highlighted in the caption (gold by default). Turn it off with `"caption_highlight": false` in `templates/default.json`.

- Edge-TTS gives a timestamp for every spoken word.
- Each word is matched back to the script text by its characters, not by word count. This keeps timing correct even when words like "AI-powered" or "CRM," are split differently by the voice engine.
- `tts.py` saves each word's start and end time in `<name>_timestamps.json` (`words`). Older files without it still work, with a plain caption.
- Each clip runs until the next segment starts, so pauses between sentences don't cause the video to drift from the audio.

---

## How B-roll search works (keyword search, not semantic search)

This project does **not** use embeddings, a vector database or classic semantic search. It uses **keyword search plus an LLM to pick the best result**.

| Stage | Method | Details |
|---|---|---|
| 1. Make keywords | LLM (Claude) | While splitting the script, Claude writes 2 to 4 concrete, visual keywords per segment. Example: the line "AI can read your emails" becomes "email inbox on laptop screen". |
| 2. Search | Keyword search (Pexels API) | The tool searches Pexels with up to 3 keywords per segment, 5 results each, and merges them into one list without duplicates (max 15 clips). |
| 3. Filter | Rule based | Clips smaller than 1440 px are removed, so the final video never looks blurry from upscaling. |
| 4. Pick best clip | LLM ranking (Claude) | Pexels gives no tags, so each clip's description comes from its URL (for example `close-up-of-woman-typing-on-laptop`). Claude reads the segment text and all candidate descriptions, then picks the best match. This is where the "meaning based" matching happens. |
| 5. Avoid repeats | Usage log | `footage_cache/usage_log.json` counts how often each clip was used. Claude is told to prefer less used clips when two are equally good. |

All segments are ranked in **one** Claude call per video, not one call per segment, to keep it fast.

---

## Tech used

| Area | Tool | Why |
|---|---|---|
| Language | Python 3.11 | Main code |
| Package manager | [uv](https://docs.astral.sh/uv/) | Installs and runs everything |
| LLM | Claude Code CLI (`claude -p`) | Script splitting, keywords and clip ranking. Uses your Claude login, so no extra LLM API key is needed |
| Voiceover | [Edge-TTS](https://github.com/rany2/edge-tts) | Free voice (`en-US-GuyNeural`) with word-level timestamps |
| Stock footage | [Pexels Video API](https://www.pexels.com/api/) | Free B-roll clips |
| Video editing | FFmpeg | Crop, scale, fade, join clips, mix audio, duck background music |
| Captions | Pillow | Draws captions as images, then FFmpeg overlays them on the video |
| Review UI | Streamlit | Browser page to review and swap clips |
| Config | python-dotenv | Loads the API key from `.env` |
| Storage | Plain JSON files | No database |

Style settings (size, font, colors, transition) live in `templates/default.json`.

---

## Installation

### 1. Requirements

| Tool | Check | Install |
|---|---|---|
| macOS | | The default caption font path is for macOS. On other systems, change `font` in `templates/default.json`. |
| uv | `uv --version` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| FFmpeg | `ffmpeg -version` | `brew install ffmpeg` |
| Claude Code CLI | `claude --version` | See [Claude Code docs](https://docs.claude.com/en/docs/claude-code) |

Python 3.11 is installed by uv automatically.

### 2. Log in to Claude

```bash
claude auth login
claude auth status
```

### 3. Install packages

From the project folder:

```bash
uv sync
```

### 4. Add your API key

```bash
cp .env.example .env
```

Open `.env` and add your key.

---

## API keys (`.env`)

Only **one** key is needed:

```
PEXELS_API_KEY=your_pexels_key_here
```

| Key | Needed | Where to get it | Cost |
|---|---|---|---|
| `PEXELS_API_KEY` | Yes | Sign up at [pexels.com/api](https://www.pexels.com/api/) | Free |
| Claude | No key | Uses your `claude auth login` session | Uses your Claude plan |
| Edge-TTS | No key | Works without login | Free |

Optional setting in the same file (not a key):

```
VIDEO_MODE=hybrid     # tech, exam or hybrid, used by make hybrid
```

Never share or commit your `.env` file.

---

## Usage

1. Put your script in `scripts/<name>.txt` (for example `scripts/mcp.txt`).
2. Run the steps. `NAME` is the file name **without** `.txt` or any other extension (`NAME=mcp`, not `NAME=mcp.txt`):

```bash
make pipeline NAME=mcp   # segment, voiceover, B-roll, draft
make review NAME=mcp     # open the review page in your browser
make final NAME=mcp      # final video (or click "Approve & Render Final" in the review page)
```

The final video is saved at `output/final/mcp.mp4`.

### All commands

| Command | What it does |
|---|---|
| `make segment NAME=x` | Split script into segments |
| `make tts NAME=x` | Make voiceover and timestamps |
| `make broll NAME=x` | Find and download B-roll clips |
| `make draft NAME=x` | Build the draft video |
| `make review NAME=x` | Open the review page |
| `make final NAME=x` | Build the final video |
| `make pipeline NAME=x` | Run segment, tts, broll and draft in one go (stock footage only) |
| `make visuals NAME=x` | Choose stock footage or an animated diagram for each segment |
| `make hybrid NAME=x` | Run segment, tts, visuals, broll and draft (stock footage + diagrams) |
| `make clean NAME=x` | Delete generated files for `x` (keeps downloaded clips) |

### Diagram mode (tech and exam videos)

`make hybrid` can replace stock footage with animated diagrams (steps, lists, comparisons, definition cards). Each part of a diagram appears when it is spoken. Set the style in `.env` with `VIDEO_MODE`, or for one run with `make hybrid NAME=x MODE=exam`.

| `VIDEO_MODE` | What you get |
|---|---|
| `tech` | Diagrams for processes and architecture, stock footage for the rest |
| `exam` | Almost every segment is a diagram (definitions, steps, lists, compare) |
| `hybrid` | Claude picks the best visual for each segment (default) |

**Going back to the old way (stock footage only):**

```bash
rm audio/<name>_visuals.json        # only needed if you ran make hybrid before
make pipeline NAME=<name>
```

`make pipeline` never makes diagrams, but `broll` and `draft` use a `_visuals.json` file if one exists for that name. Delete it to get stock footage for every segment (then run `make broll` again, because diagram segments had no clip downloaded).

| I want | Command |
|---|---|
| Stock footage only | `make pipeline NAME=x` |
| Stock + diagrams (Claude chooses) | `make hybrid NAME=x` |
| Mostly diagrams (exam notes) | `make hybrid NAME=x MODE=exam` |
| Tech explainer | `make hybrid NAME=x MODE=tech` |

Diagram types: `flow` (steps), `list` (points), `compare` (two columns), `card` (definition or formula). If a diagram can't be built, that segment uses stock footage.

### Tips

- **Background music:** put an `.mp3` in `templates/music/` (the first file by name is used). It loops if the video is longer, fades in and out, and drops lower while the voice speaks. Music files are not committed to git, so add your own after cloning. Royalty-free sources: Pixabay Music, YouTube Audio Library.
- **Music and caption settings** (`templates/default.json`): `music_volume` (default 0.3), `music_fade_in`, `music_fade_out`, `caption_highlight`, `diagram_font_size`.
- **Don't rerun `make pipeline` after reviewing.** It splits the script again and picks new clips. Use `make draft` or `make final` instead.
- **Moved the project folder?** Run `rm -rf .venv && uv sync`.

---

## Project structure

```
pipeline/          Python code for all steps (plan_visuals.py and diagram_render.py add diagrams)
scripts/           Your input scripts (.txt)
templates/         Style settings (default.json) and music/ (your own .mp3, not in git)
demo/              Standalone diagram video demo (diagram_demo.py)
audio/             Generated: voiceover, segments, timestamps, B-roll JSON
footage_cache/     Generated: downloaded Pexels clips + usage_log.json
output/draft/      Generated: draft videos
output/final/      Generated: final videos
docs/              Spec and architecture notes
```

---

## Diagram

```mermaid
flowchart TD
    A["📝 Script<br/>scripts/name.txt"] --> B["1. Segment<br/>Claude splits script<br/>+ writes visual keywords"]

    B --> C["2. Voiceover<br/>Edge-TTS makes audio<br/>+ word timestamps"]
    B --> D["3. B-roll search<br/>Pexels keyword search"]

    D --> E["Filter clips<br/>remove low resolution"]
    E --> F["Claude ranks clips<br/>picks best match per segment"]
    F --> G["Download clips<br/>footage_cache/"]

    C --> H["4. Assemble with FFmpeg<br/>crop to square, captions,<br/>fades, voiceover, music"]
    G --> H
    T["templates/default.json<br/>style settings"] --> H

    H --> I["🎬 Draft video<br/>half resolution"]
    I --> J{"5. Review in browser<br/>Streamlit"}
    J -- "Swap a clip" --> H
    J -- "Approve" --> K["✅ Final video<br/>1440 x 1440"]
```
