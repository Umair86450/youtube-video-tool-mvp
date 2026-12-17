# ADR: Local Low-Cost MVP Architecture — LinkedIn/Social Video Tool

**Status:** Proposed
**Date:** 2026-07-16
**Deciders:** Project owner

## Context

MVP prototype banana hai jo local machine pe chale, cost near-zero rahe, aur pipeline ki accuracy (B-roll matching, voice sync) test ki ja sake — target output **LinkedIn/social feed ke liye short-form (30 sec–3 min), square ya vertical video** hai, long-form YouTube nahi. LLM component ke liye **Claude Code CLI** (`claude -p`) use hoga — DeepSeek API ke bajaye — kyunki ye already installed/authenticated hai aur script se easily call ho sakta hai.

## Decision

Ek Python-based local pipeline banayenge jo Claude Code CLI ko script segmentation, keyword extraction, aur B-roll ranking ke liye subprocess ke through call kare — sath mein free/open-source tools (Edge-TTS, Pexels, FFmpeg) use karte hue.

---

## Architecture Diagram

```mermaid
flowchart TD
    A["Script Input\n(scripts/*.txt)"] --> B["Claude Code CLI\n(claude -p --output-format json)\nSegmentation + Keyword Extraction"]
    B --> C["Edge-TTS\nVoiceover + Word Timestamps (Free)"]
    C --> D["Pexels API\nB-roll Search (Free)"]
    D --> E["Claude Code CLI\n(claude -p --output-format json)\nBest Clip Ranking"]
    E --> F["FFmpeg (Local)\nAssemble: clips + audio + text overlay"]
    F --> G["Draft Video (output/draft/)"]
    G --> H["Streamlit Review UI (localhost)"]
    H -->|Approve| I["FFmpeg Final Render\n(output/final/)"]
    H -->|Adjust| E
```

---

## How Claude Code CLI Fits In (LLM Layer)

Har jagah jahan pehle DeepSeek API call hoti thi, wahan ab **shell se `claude -p` call** hogi:

```bash
# Script segmentation + keyword extraction
cat scripts/topic1.txt | claude -p --output-format json \
  "Split this script into ~5 second spoken segments. For each segment return {text, keywords[]} as JSON array."

# B-roll clip ranking (candidates already fetched from Pexels)
claude -p --output-format json \
  "Given this script segment and these 10 candidate video descriptions, return the index of the best match as JSON {best_index}."
```

- Python pipeline `subprocess.run(["claude", "-p", "--output-format", "json", prompt], capture_output=True)` se call karega
- `--output-format json` se structured response milega, parsing easy hogi
- Agar consistent behavior chahiye across calls, `--append-system-prompt` use kar sakte hain (e.g. "Always respond with valid JSON only")
- `--max-turns 1` set karna theek rahega kyunki ye single-shot analysis calls hain, agentic back-and-forth nahi chahiye

**Cost note:** Claude Code CLI ka cost aapke plan pe depend karta hai:
- Agar **Claude subscription** (Pro/Max) se login hai → per-call koi extra metered cost nahi, subscription usage limits ke andar
- Agar **API/Console billing** (`claude auth login --console`) se login hai → per-token pay-as-you-go, DeepSeek se costlier hoga per-call, lekin usage low volume (MVP testing) mein negligible rahega

---

## Options Considered

### Option A: Claude Code CLI (chosen)
| Dimension | Assessment |
|---|---|
| Complexity | Low — subprocess call, already authenticated |
| Cost | Subscription: ~free per call / API: metered but low volume for MVP |
| Scalability | Medium — CLI startup overhead per call adds up at scale |
| Team familiarity | High — already using it daily |

**Pros:** Zero extra setup, no separate API key management, good JSON output support
**Cons:** CLI process spawn overhead per call (slower than direct API for high-volume production)

### Option B: DeepSeek API (direct HTTP)
| Dimension | Assessment |
|---|---|
| Complexity | Medium — need HTTP client, key management |
| Cost | Very low, pay-per-token |
| Scalability | High — direct API, no process overhead |
| Team familiarity | Medium |

**Pros:** Cheaper at scale, faster for high-volume batch calls
**Cons:** Separate key/setup needed

**Trade-off:** MVP/testing scale pe Claude Code CLI ka convenience jyada matter karta hai overhead se. Agar production scale (100s of videos) pe jana ho, tab DeepSeek/direct API pe switch karna cost-effective hoga.

---

## Tech Stack (Full List)

| Component | Tool | Cost |
|---|---|---|
| Script segmentation + B-roll ranking | Claude Code CLI (`claude -p`) | Subscription-included / low API usage |
| Voiceover (TTS) | Edge-TTS (free) | Free — includes word timestamps |
| B-roll footage | Pexels API | Free |
| Video assembly/render | FFmpeg (local) | Free |
| Background music | Pixabay Music (manual pack) | Free |
| Review interface | Streamlit (local) | Free |
| Storage | Local filesystem | Free |

---

## Folder Structure (as created)

```
youtube-video-tool-mvp/
  scripts/          # input scripts (.txt)
  audio/             # generated voiceovers + timestamps (.json)
  footage_cache/     # downloaded B-roll clips
  templates/         # channel style config (single template for MVP)
  output/            # draft + final rendered videos
  pipeline/          # Python pipeline modules
  docs/              # this architecture doc + plan
```

---

## Consequences

- **Easier:** No separate LLM API key/billing setup — reuses existing Claude Code auth
- **Easier:** Structured JSON output reduces parsing errors vs free-text LLM responses
- **Easier:** At this project's actual scale (30 sec–3 min post = ~6–35 segments), CLI subprocess overhead barely matters — batching is still good practice but not the bottleneck it would be for a long-form video
- **Revisit later:** If this expands to long-form video or high daily volume across many posts, benchmark Claude Code CLI vs direct API cost/speed before committing long-term

---

## Action Items

1. [ ] Confirm Claude Code CLI auth mode (subscription vs `--console` API billing) — affects cost model
2. [ ] Write `pipeline/segment.py` — calls `claude -p --output-format json` for script segmentation (batch multiple segments per call to reduce overhead)
3. [ ] Write `pipeline/tts.py` — Edge-TTS voiceover + timestamp extraction
4. [ ] Write `pipeline/broll_match.py` — Pexels search + `claude -p` ranking
5. [ ] Write `pipeline/assemble.py` — FFmpeg composition
6. [ ] Write `pipeline/review_ui.py` — Streamlit review app
7. [ ] Test end-to-end on a 30 sec–2 minute script (LinkedIn-length), measure accuracy before scaling to more posts/volume
