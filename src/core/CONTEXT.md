# Core Subsystem — NLU, Memory & IPC

## Purpose
Deterministic command parsing, CPU approximate phrase matching, short-term multi-turn context, SQLite routine persistence, and the UNIX socket IPC server.

## Inputs
- Spoken or CLI text strings (`src.daemon`, `src.cli`)
- `../../CONTEXT.md` (Zero-LLM & safety invariants)

## Modules
- `intent_parser.py` — Strict-priority regex router, clause splitter, confirmation & history rules
- `phrase_matcher.py` — CPU `char_wb` (2–4) TF-IDF paraphrase matcher (`< 3 ms`)
- `conversation_context.py` — 8-turn / 90s sliding memory, pronoun carry-over, `recall_turn` cursor
- `memory_store.py` — Thread-safe SQLite store (`~/.local/share/mini-alexa/memory.db`)
- `note_formatter.py` — Extractive Markdown, note command matching, and session summaries
- `command_router.py` and `platform_adapter.py` — Shared state actions and host action routing
- `android_bridge.py` — Chaquopy JSON boundary and note formatting
- `web_search.py` and `web_targets.py` — Host-neutral privacy-checked lookup and URL validation
- `ipc_server.py` — Non-blocking UNIX socket (`events.sock`) & atomic `state.json`

## Check
```bash
.venv/bin/python -m py_compile src/core/*.py && .venv/bin/pytest -q tests/core/
```
