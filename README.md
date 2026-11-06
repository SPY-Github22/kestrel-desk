# Mini Alexa Lockscreen

A lightweight, local voice-controlled background service for Linux (KDE Plasma, PipeWire) that listens for voice commands even when the lockscreen is active, controlling Spotify playback, song search/selection, and audio volume.

**No LLMs Used**: Powered purely by offline acoustic keyword spotting, Vosk acoustic speech-to-text, and deterministic intent parsing.

---

## Features
- **Zero LLM / 100% Local**: No API keys required, no local LLM heavy compute.
- **Wake Word Detection**: Low-CPU keyword spotting for `"Alexa"` / `"Hey Alexa"`.
- **Acoustic STT**: Offline Vosk speech recognizer captures and transcribes spoken commands in milliseconds.
- **Glowing Circular Overlay**: Alexa-style glowing antialiased ring with animated pulses (Listening cyan, Processing violet, Responding green) and live playback badges (`"Playing: <Song Name>"`).
- **Spoken Voice Feedback**: Responds aloud (`"Playing Bohemian Rhapsody"`, `"Volume 70 percent"`, `"Muted"`, etc.) via offline `espeak-ng`.
- **Native Spotify & PipeWire Integration**: Controls playback directly via MPRIS 2.0 D-Bus and system volume via PipeWire (`wpctl`).
- **Lockscreen Persistent**: Continues receiving microphone audio and manipulating MPRIS media controls while KScreenLocker is active.

---

## Spoken Commands Cheat Sheet

| Voice Command | Action | Spoken Response |
| :--- | :--- | :--- |
| *"Alexa, play Bohemian Rhapsody"* | Searches & plays song on Spotify | *"Playing Bohemian Rhapsody"* |
| *"Alexa, put on Starboy"* | Searches & plays track | *"Playing Starboy"* |
| *"Alexa, pause"* / *"Stop"* | Pauses Spotify playback | *"Paused"* |
| *"Alexa, resume"* / *"Play"* | Resumes Spotify playback | *"Resuming Spotify"* |
| *"Alexa, next"* / *"Skip"* | Skips to the next track | *"Next track"* |
| *"Alexa, previous"* / *"Back"* | Skips to the previous track | *"Previous track"* |
| *"Alexa, volume up"* (or *"louder"*) | Increases volume (+5% or custom step) | *"Volume 75 percent"* |
| *"Alexa, volume down"* (or *"quieter"*) | Decreases volume (-5% or custom step) | *"Volume 65 percent"* |
| *"Alexa, set volume to 50 percent"* | Sets volume to exact level (0–100%) | *"Volume 50 percent"* |
| *"Alexa, mute"* / *"Silence"* | Mutes system audio sink | *"Muted"* |
| *"Alexa, unmute"* | Unmutes system audio sink | *"Unmuted"* |
| *"Alexa, what's playing?"* | Queries active track metadata | *"Now playing <Title> by <Artist>"* |

---

## Quick Start

### 1. Run Directly in Terminal
```bash
cd /home/sudpy/mini-alexa-lockscreen
./start.sh
```

Optional CLI flags:
- `--headless`: Run without the circular GUI overlay (audio & TTS only).
- `--no-tts`: Disable spoken voice responses.
- `--debug`: Enable verbose diagnostic logging.

### 2. Run as a Systemd Background Service
To have Mini Alexa run automatically on login and stay active across lockscreens:

```bash
mkdir -p ~/.config/systemd/user
cp /home/sudpy/mini-alexa-lockscreen/mini-alexa.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now mini-alexa.service
```

To check service logs:
```bash
journalctl --user -u mini-alexa.service -f
```

---

## Running the Automated Test Suite
```bash
cd /home/sudpy/mini-alexa-lockscreen
.venv/bin/pytest -v
```
