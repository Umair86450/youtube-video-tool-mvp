.PHONY: help install segment tts visuals broll draft final review pipeline hybrid clean

NAME ?= topic1
# MODE overrides VIDEO_MODE from .env for this run: tech, exam or hybrid
MODE ?=

help:
	@echo "Usage: make <target> [NAME=topic1]"
	@echo ""
	@echo "  install   uv sync (install/refresh dependencies)"
	@echo "  segment   split scripts/\$$(NAME).txt into segments (Claude CLI)"
	@echo "  tts       generate voiceover + timestamps (Edge-TTS)"
	@echo "  visuals   choose stock or diagram per segment (VIDEO_MODE: tech, exam, hybrid)"
	@echo "  broll     match + download B-roll clips (Pexels + Claude CLI)"
	@echo "  draft     render draft video (540x540, fast)"
	@echo "  final     render final video (1080x1080, high quality)"
	@echo "  review    open the Streamlit review UI"
	@echo "  pipeline  run segment -> tts -> broll -> draft in sequence"
	@echo "  hybrid    run segment -> tts -> visuals -> broll -> draft (stock + diagrams)"
	@echo "  clean     remove generated audio/output artifacts (keeps footage_cache)"

install:
	uv sync

segment:
	uv run python pipeline/segment.py scripts/$(NAME).txt

tts:
	uv run python pipeline/tts.py $(NAME)

visuals:
	uv run python pipeline/plan_visuals.py $(NAME) $(if $(MODE),--mode $(MODE))

broll:
	uv run python pipeline/broll_match.py $(NAME)

draft:
	uv run python pipeline/assemble.py $(NAME) --mode draft

final:
	uv run python pipeline/assemble.py $(NAME) --mode final

review:
	uv run streamlit run pipeline/review_ui.py -- $(NAME)

pipeline: segment tts broll draft

hybrid: segment tts visuals broll draft

clean:
	rm -f audio/$(NAME)_segments.json audio/$(NAME)_timestamps.json audio/$(NAME)_broll.json audio/$(NAME)_visuals.json audio/$(NAME).mp3
	rm -f output/draft/$(NAME).mp4 output/final/$(NAME).mp4
