"""Review UI: Streamlit app for reviewing a draft video, swapping B-roll
clips per segment, and triggering the final render.

Run with: uv run streamlit run pipeline/review_ui.py -- <name>
(Streamlit passes anything after `--` through to sys.argv.)
"""

import json
import subprocess
import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent))
import broll_match  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AUDIO_DIR = PROJECT_ROOT / "audio"
OUTPUT_DIR = PROJECT_ROOT / "output"
ASSEMBLE_SCRIPT = PROJECT_ROOT / "pipeline" / "assemble.py"


def get_name() -> str:
    if len(sys.argv) < 2:
        st.error("No project name given. Run: uv run streamlit run pipeline/review_ui.py -- <name>")
        st.stop()
    return sys.argv[1]


def load_state(name: str):
    segments = json.loads((AUDIO_DIR / f"{name}_segments.json").read_text(encoding="utf-8"))
    broll = json.loads((AUDIO_DIR / f"{name}_broll.json").read_text(encoding="utf-8"))
    return segments, broll


def save_broll(name: str, broll: list):
    (AUDIO_DIR / f"{name}_broll.json").write_text(json.dumps(broll, indent=2), encoding="utf-8")


def swap_clip(name: str, broll: list, segment_id: int, new_video: dict) -> list:
    video_file = broll_match.pick_video_file(new_video)
    if not video_file:
        st.error("Selected clip has no usable video file")
        return broll

    clip_id = str(new_video["id"])
    local_path = broll_match.download_clip(video_file, clip_id)
    rel_path = str(local_path.relative_to(PROJECT_ROOT))

    for entry in broll:
        if entry["segment_id"] == segment_id:
            entry["clip_id"] = clip_id
            entry["local_path"] = rel_path
            entry["clip_duration"] = new_video.get("duration", 0)
            break

    usage_log = broll_match.load_usage_log()
    log_entry = usage_log.get(clip_id, {"used_count": 0, "last_used_segment": None})
    log_entry["used_count"] += 1
    log_entry["last_used_segment"] = segment_id
    usage_log[clip_id] = log_entry
    broll_match.save_usage_log(usage_log)

    save_broll(name, broll)
    return broll


def run_assemble(name: str, mode: str):
    return subprocess.run(
        [sys.executable, str(ASSEMBLE_SCRIPT), name, "--mode", mode],
        capture_output=True, text=True,
    )


def main():
    st.set_page_config(page_title="Video Review", layout="wide")
    name = get_name()
    segments, broll = load_state(name)
    broll_by_seg = {b["segment_id"]: b for b in broll}
    visuals_path = AUDIO_DIR / f"{name}_visuals.json"
    diagram_by_seg = {}
    if visuals_path.exists():
        diagram_by_seg = {
            v["segment_id"]: v["diagram"]
            for v in json.loads(visuals_path.read_text(encoding="utf-8")) if v["mode"] == "diagram"
        }

    st.title(f"Review: {name}")

    draft_path = OUTPUT_DIR / "draft" / f"{name}.mp4"
    col_a, col_b = st.columns([3, 1])
    with col_a:
        if draft_path.exists():
            st.video(str(draft_path))
        else:
            st.warning(f"No draft found at {draft_path} - run assemble.py --mode draft first")
    with col_b:
        if st.button("Re-render draft preview"):
            with st.spinner("Rendering draft..."):
                result = run_assemble(name, "draft")
            if result.returncode == 0:
                st.rerun()
            else:
                st.error(f"Draft render failed:\n{result.stderr}")

    st.header("Segments")
    for seg in segments:
        seg_id = seg["id"]
        entry = broll_by_seg.get(seg_id)
        cols = st.columns([1, 2, 1])

        with cols[0]:
            if seg_id in diagram_by_seg:
                st.info(f"Diagram: {diagram_by_seg[seg_id]['type']}")
            elif entry:
                clip_path = PROJECT_ROOT / entry["local_path"]
                if clip_path.exists():
                    st.video(str(clip_path))
                st.caption(f"clip {entry['clip_id']}")
            else:
                st.warning("No clip assigned")

        with cols[1]:
            st.write(f"**Segment {seg_id}**: {seg['text']}")
            st.caption(f"Keywords: {', '.join(seg['keywords'])}")

        with cols[2]:
            if seg_id not in diagram_by_seg and st.button("Show alternatives", key=f"alt_{seg_id}"):
                st.session_state[f"show_alt_{seg_id}"] = True

        if st.session_state.get(f"show_alt_{seg_id}"):
            # Cache candidates per segment in session_state - without this, every
            # rerun (triggered by ANY button click anywhere on the page, not just
            # this segment's) re-fetched from Pexels for every currently-open
            # "alternatives" panel, wasting API calls unrelated to what was clicked.
            cache_key = f"candidates_{seg_id}"
            if cache_key not in st.session_state:
                api_key = broll_match.load_api_key()
                keywords = seg["keywords"] or [seg["text"][:50]]
                st.session_state[cache_key] = broll_match.search_candidates_multi_keyword(keywords, api_key)
            candidates = st.session_state[cache_key]

            if not candidates:
                st.info("No alternative clips found for these keywords")
            else:
                alt_cols = st.columns(min(len(candidates), 5))
                for i, video in enumerate(candidates[:5]):
                    with alt_cols[i]:
                        st.image(video["image"], use_container_width=True)
                        if st.button("Use this", key=f"use_{seg_id}_{video['id']}"):
                            broll = swap_clip(name, broll, seg_id, video)
                            st.session_state[f"show_alt_{seg_id}"] = False
                            del st.session_state[cache_key]
                            st.rerun()

        st.divider()

    st.header("Approve")
    if st.button("Approve & Render Final", type="primary"):
        with st.spinner("Rendering final video..."):
            result = run_assemble(name, "final")
        if result.returncode == 0:
            st.success(result.stdout)
            final_path = OUTPUT_DIR / "final" / f"{name}.mp4"
            if final_path.exists():
                st.video(str(final_path))
        else:
            st.error(f"Final render failed:\n{result.stderr}")


if __name__ == "__main__":
    main()
