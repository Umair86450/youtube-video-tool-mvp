.PHONY: help install segment tts broll draft final review pipeline clean

NAME ?= topic1

help:
	@echo "Usage: make <target> [NAME=topic1]"
	@echo ""
	@echo "  install   uv sync (install/refresh dependencies)"
	@echo "  segment   split scripts/\$$(NAME).txt into segments (Claude CLI)"
	@echo "  tts       generate voiceover + timestamps (Edge-TTS)"
	@echo "  broll     match + download B-roll clips (Pexels + Claude CLI)"
	@echo "  draft     render draft video (540x540, fast)"
	@echo "  final     render final video (1080x1080, high quality)"
	@echo "  review    open the Streamlit review UI"
	@echo "  pipeline  run segment -> tts -> broll -> draft in sequence"
	@echo "  clean     remove generated audio/output artifacts (keeps footage_cache)"

install:
	uv sync

segment:
	uv run python pipeline/segment.py scripts/$(NAME).txt

tts:
	uv run python pipeline/tts.py $(NAME)

broll:
	uv run python pipeline/broll_match.py $(NAME)

draft:
	uv run python pipeline/assemble.py $(NAME) --mode draft

final:
	uv run python pipeline/assemble.py $(NAME) --mode final

review:
	uv run streamlit run pipeline/review_ui.py -- $(NAME)

pipeline: segment tts broll draft

clean:
	rm -f audio/$(NAME)_segments.json audio/$(NAME)_timestamps.json audio/$(NAME)_broll.json audio/$(NAME).mp3
	rm -f output/draft/$(NAME).mp4 output/final/$(NAME).mp4
