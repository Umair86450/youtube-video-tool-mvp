"""Visual planning: audio/*_segments.json -> audio/*_visuals.json

Decides, per segment, whether the picture should be stock footage (`stock`) or
a generated diagram (`diagram`), and for diagram segments writes the diagram
spec (see diagram_render.py for the shapes). One Claude Code CLI call per script.

VIDEO_MODE (from .env or --mode) changes how the choice is made:
  tech    technical explainer: diagrams for processes and architecture, footage for the rest
  exam    exam notes: almost every segment is a diagram (definitions, steps, lists, compare)
  hybrid  Claude picks whatever explains each segment best (default)

Any segment Claude gets wrong (bad JSON, bad spec) falls back to `stock`, so the
video can always be built.
"""

import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from diagram_render import normalize_spec  # noqa: E402
from segment import call_claude_cli, extract_json_array  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AUDIO_DIR = PROJECT_ROOT / "audio"

MODES = ("tech", "exam", "hybrid")

MODE_RULES = {
    "tech": (
        "Mode: TECH explainer. Use a diagram when the segment describes a process, pipeline, architecture, "
        "steps, a list of parts, or a comparison of technologies. Use stock footage for human scenes, "
        "intros, opinions and real-world examples. Expect roughly half the segments to be diagrams."
    ),
    "exam": (
        "Mode: EXAM notes. Almost every segment must be a diagram (at least 80%). Definitions and formulas "
        "-> card. Steps or cause and effect -> flow. Several parallel points -> list. Two things contrasted "
        "-> compare. Use stock only for a pure greeting or closing line with nothing to study."
    ),
    "hybrid": (
        "Mode: HYBRID. For each segment pick whatever explains it best. Use a diagram only when it teaches "
        "more than footage would (process, structure, definition, comparison). Otherwise use stock."
    ),
}

PROMPT = """You plan the visuals for a short educational video. For each voiceover segment below, choose "stock" (stock footage) or "diagram" (an animated diagram shown instead of footage).

{rules}

Diagram types and exact shapes:
- flow: {{"type":"flow","title":"","items":[{{"label":"","sub":""}}]}}  2 to 6 steps, shown in order
- list: {{"type":"list","title":"","items":[{{"label":""}}]}}  2 to 5 points
- compare: {{"type":"compare","title":"","left":{{"title":"","points":[""]}},"right":{{"title":"","points":[""]}}}}  2 to 4 points per side
- card: {{"type":"card","title":"","text":""}}  one definition, rule or formula

Diagram rules:
- Text must be SHORT: title max 4 words, label max 3 words, sub max 4 words, point max 6 words, card text max 20 words.
- Items must follow the order the segment speaks them, so each part can appear when it is said.
- The diagram must show what the segment says. Do not add facts that are not in the segment.

Return ONLY a raw JSON array with one entry per segment, in this exact shape (no markdown fences, no explanation):
[
  {{"segment_id": 0, "mode": "stock"}},
  {{"segment_id": 1, "mode": "diagram", "diagram": {{"type": "flow", "title": "...", "items": [...]}}}}
]

Segments:
{segments}
"""


def resolve_mode(argv: list) -> str:
    load_dotenv(PROJECT_ROOT / ".env")
    mode = None
    if "--mode" in argv:
        mode = argv[argv.index("--mode") + 1]
    mode = (mode or os.environ.get("VIDEO_MODE") or "hybrid").strip().lower()
    if mode not in MODES:
        raise SystemExit(f"Unknown VIDEO_MODE '{mode}' - use one of: {', '.join(MODES)}")
    return mode


def build_visuals(segments: list, mode: str) -> list:
    listing = "\n".join(f'{s["id"]}: {s["text"]}' for s in segments)
    prompt = PROMPT.format(rules=MODE_RULES[mode], segments=listing)
    answer = extract_json_array(call_claude_cli(prompt))
    by_id = {a.get("segment_id"): a for a in answer if isinstance(a, dict)}

    visuals = []
    for seg in segments:
        entry = by_id.get(seg["id"])
        choice = {"segment_id": seg["id"], "mode": "stock"}
        if entry and entry.get("mode") == "diagram":
            try:
                choice = {"segment_id": seg["id"], "mode": "diagram", "diagram": normalize_spec(entry.get("diagram"))}
            except ValueError as e:
                print(f"WARNING: segment {seg['id']} diagram rejected ({e}) - using stock footage", file=sys.stderr)
        elif entry is None:
            print(f"WARNING: no plan returned for segment {seg['id']} - using stock footage", file=sys.stderr)
        visuals.append(choice)
    return visuals


def main():
    args = [a for a in sys.argv[1:]]
    if not args or args[0].startswith("--"):
        print("Usage: uv run python pipeline/plan_visuals.py <name> [--mode tech|exam|hybrid]", file=sys.stderr)
        sys.exit(1)
    name = args[0]
    mode = resolve_mode(args)

    segments_path = AUDIO_DIR / f"{name}_segments.json"
    if not segments_path.exists():
        print(f"Segments file not found: {segments_path} (run segment.py first)", file=sys.stderr)
        sys.exit(1)

    segments = json.loads(segments_path.read_text(encoding="utf-8"))
    visuals = build_visuals(segments, mode)

    out_path = AUDIO_DIR / f"{name}_visuals.json"
    out_path.write_text(json.dumps(visuals, indent=2, ensure_ascii=False), encoding="utf-8")

    diagrams = sum(1 for v in visuals if v["mode"] == "diagram")
    print(f"Mode '{mode}': {diagrams} diagram + {len(visuals) - diagrams} stock segments -> {out_path}")


if __name__ == "__main__":
    main()
