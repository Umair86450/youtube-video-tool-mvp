---
name: pipeline-contracts
description: JSON schema contracts between this project's pipeline stages (segment.py, tts.py, broll_match.py, assemble.py, review_ui.py). Keeps field names and file locations consistent whenever editing any pipeline/*.py file, so stages never silently drift apart.
user-invocable: false
---

# Pipeline Data Contracts

This project has no database — every stage hands off to the next via plain JSON files on disk. These schemas are the source of truth (also documented in `docs/spec.md` §3). When editing any `pipeline/*.py` file, the fields below must match exactly — a renamed key in one stage silently breaks a later stage with no error at the point of the actual mistake.

## Segments — `audio/<name>_segments.json`
Produced by `segment.py`. Consumed by `tts.py` and `broll_match.py`.
```json
[
  { "id": 0, "text": "In 1943, the German army faced their worst winter yet.", "keywords": ["winter war", "german army", "snow", "1943"] }
]
```
- `id` is a zero-based integer, must be contiguous and match array index
- `keywords` is always an array, even for a single keyword

## Timestamps — `audio/<name>_timestamps.json`
Produced by `tts.py`. Consumed by `assemble.py` (for text-overlay timing) and `review_ui.py`.
```json
[
  { "segment_id": 0, "start": 0.0, "end": 5.8,
    "words": [ { "text": "In", "start": 0.0, "end": 0.2 } ] }
]
```
- `words` is optional (older files lack it). Word `start`/`end` are seconds on the full voiceover track. `assemble.py` uses it for word-by-word caption highlight and falls back to a static caption when it is missing.
- `segment_id` must reference an `id` from the segments file — never introduce a separate numbering scheme
- `start`/`end` are floats, seconds, relative to the full voiceover track (not per-segment-relative)

## Visuals — `audio/<name>_visuals.json` (optional)
Produced by `plan_visuals.py`. Consumed by `broll_match.py`, `assemble.py`, `review_ui.py`. If absent, every segment is stock.
```json
[
  { "segment_id": 0, "mode": "stock" },
  { "segment_id": 1, "mode": "diagram", "diagram": { "type": "card", "title": "Pixel", "text": "Every pixel is a number." } }
]
```
- `mode` is `stock` or `diagram`; `diagram` exists only when mode is `diagram`
- Diagram types and limits are defined by `normalize_spec()` in `diagram_render.py`
- Diagram segments have no entry in the broll file

## B-roll matches — `audio/<name>_broll.json`
Produced by `broll_match.py`. Consumed by `assemble.py` and `review_ui.py`.
```json
[
  { "segment_id": 0, "clip_id": "857195", "local_path": "footage_cache/857195_1920x1440.mp4", "clip_duration": 12 }
]
```
- `clip_id` is the Pexels clip ID as a string (not int)
- `local_path` is relative to the project root, not absolute — filename is `{clip_id}_{width}x{height}.mp4`, not just `{clip_id}.mp4`. The resolution suffix is deliberate: it lets a future `MIN_DIMENSION` increase in `broll_match.py` re-download a sharper file instead of silently reusing a smaller cached one under the same name.
- `clip_duration` is the source clip's full length in seconds (from Pexels' own `duration` field). `assemble.py` uses it to skip a bit into the clip before trimming to the segment's needed duration - many stock clips open on a static/empty establishing shot, and always starting at t=0 could mean a short segment shows nothing but that dead intro. A missing/zero value falls back to the old loop-from-start behavior.

## Usage log — `footage_cache/usage_log.json`
Read/updated by `broll_match.py` only.
```json
{ "857195": { "used_count": 3, "last_used_segment": 0 } }
```

## Style template — `templates/default.json`
Read by `assemble.py` only, never written by the pipeline.
```json
{ "font": "Arial Bold", "text_color": "#FFFFFF", "highlight_color": "#FFD700", "transition": "fade", "transition_duration": 0.3, "lower_third_position": "bottom-left" }
```

## Rule of thumb

If a change to one of these files' shape is needed, update `docs/spec.md` §3 and every stage that reads/writes that file in the same change — never let the code and the spec disagree.
