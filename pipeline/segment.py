"""Script segmentation: scripts/*.txt -> audio/*_segments.json

Splits a voiceover script into ~5 second spoken segments with visual-search
keywords per segment, using the Claude Code CLI as the LLM layer (see
docs/architecture.md for why: reuses existing `claude auth login`, no
separate API key/billing to manage).
"""

import json
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AUDIO_DIR = PROJECT_ROOT / "audio"

SEGMENTATION_PROMPT_TEMPLATE = '''Split the following voiceover script into short spoken segments of roughly 5 seconds each, breaking at natural sentence or clause boundaries (not a strict word count).

For each segment, extract 2-4 keywords describing the visual concept that segment needs for stock-footage search. Keywords must be concrete and visual (e.g. "city skyline at night", "person typing on laptop"), not abstract ideas.

Return ONLY a raw JSON array, no markdown code fences, no explanation, in this exact shape:
[
  {{"id": 0, "text": "...", "keywords": ["...", "..."]}}
]

Script:
"""
{script}
"""
'''


def call_claude_cli(prompt: str) -> str:
    result = subprocess.run(
        [
            "claude",
            "-p",
            "--output-format",
            "json",
            "--max-turns",
            "1",
            "--append-system-prompt",
            "Respond with raw JSON only. No markdown code fences. No explanation before or after the JSON.",
            prompt,
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    if result.returncode != 0:
        raise RuntimeError(f"claude CLI failed (exit {result.returncode}): {result.stderr.strip()}")

    outer = json.loads(result.stdout)
    # Newer CLI versions return a list of events; the answer is in the "result" event.
    if isinstance(outer, list):
        outer = next((e for e in reversed(outer) if e.get("type") == "result"), {})
    text = outer.get("result", "")
    if not text:
        raise RuntimeError(f"claude CLI returned no result field: {result.stdout[:500]}")
    return text


def extract_json_array(text: str) -> list:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```", 2)[1]
        if text.startswith("json"):
            text = text[len("json"):]
        text = text.strip()
    return json.loads(text)


def segment_script(script_path: Path) -> list:
    script_text = script_path.read_text(encoding="utf-8").strip()
    if not script_text:
        raise ValueError(f"Script file is empty: {script_path}")

    prompt = SEGMENTATION_PROMPT_TEMPLATE.format(script=script_text)
    response_text = call_claude_cli(prompt)
    segments = extract_json_array(response_text)

    for i, seg in enumerate(segments):
        seg["id"] = i  # normalize — enforce contiguous ids matching array index per pipeline-contracts
        if "text" not in seg or "keywords" not in seg:
            raise ValueError(f"Segment {i} missing required fields: {seg}")
        if not isinstance(seg["keywords"], list):
            raise ValueError(f"Segment {i} keywords must be a list: {seg}")

    return segments


def main():
    if len(sys.argv) != 2:
        print("Usage: uv run python pipeline/segment.py scripts/<name>.txt", file=sys.stderr)
        sys.exit(1)

    script_path = Path(sys.argv[1])
    if not script_path.exists():
        print(f"Script file not found: {script_path}", file=sys.stderr)
        sys.exit(1)

    name = script_path.stem
    segments = segment_script(script_path)

    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    out_path = AUDIO_DIR / f"{name}_segments.json"
    out_path.write_text(json.dumps(segments, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"Wrote {len(segments)} segments to {out_path}")


if __name__ == "__main__":
    main()
