# Context & Architecture Contract — Mini Alexa

## Scope & Inputs

- **Runtime Entry:** `mini-alexa.service` executes `.venv/bin/python /home/sudpy/mini-alexa-lockscreen/src/daemon.py`.
- **Config File:** [config.json](./config.json) (gitignored) / [config.example.json](./config.example.json).
- **Audio & Wake Model:** [models/vosk-model-small-en-us-0.15/](./models/vosk-model-small-en-us-0.15/) + [assets/wake_chime.wav](./assets/wake_chime.wav).
- **Do NOT load:** `.venv/`, `models/`, `.git/`, or `.pytest_cache/` into agent context.

## Invariants

1. **Zero LLM Policy:** Never load Ollama or local LLMs into GPU VRAM; NLU, context memory, and OCR run on CPU (`< 20 ms` fast path; Tesseract CPU-only on demand).
2. **Thread-Safe QtDBus & Overlays:** All `QWidget` UI calls (`ScreenPointerOverlay`, `AlexaLockscreenWidget`) and `QDBusConnection.sessionBus()` callbacks must execute on Qt's main GUI thread via signals; worker threads wait on `threading.Event`.
3. **Unique Per-Process D-Bus Names:** `KWinWindowProvider` binds `org.minialexa.ScreenLocator.p{pid}` so CLI fallback never collides with the active daemon.
4. **Window Matching Priority:** `ScreenLocator._match_score` ranks exact `resource_class`/`resource_name` matches above captions and excludes terminal titles when targeting non-terminal apps.
5. **Safety Boundary:** Pointer queries (`FIND_ON_SCREEN`) only display visual guidance; UI clicks require explicit click commands, with confirmation on risky actions.

## Check

```bash
cd /home/sudpy/mini-alexa-lockscreen && .venv/bin/python -m py_compile src/*.py && .venv/bin/pytest -q
```
