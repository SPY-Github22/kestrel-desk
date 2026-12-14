# Mini Alexa Lockscreen

A lightweight, local voice-controlled background service for Linux (KDE Plasma, PipeWire) that listens for voice commands even when the lockscreen is active, controlling Spotify playback, song search/selection, and audio volume.

**No LLMs Used**: Powered purely by offline acoustic keyword spotting, Vosk acoustic speech-to-text, and deterministic intent parsing.

---

## Features
- **Zero LLM / 100% Local**: No API keys required, no local LLM heavy compute.
- **Wake Word Detection**: Low-CPU keyword spotting for `"Alexa"` / `"Hey Alexa"`.
- **Acoustic STT**: Offline Vosk speech recognizer captures and transcribes spoken commands in milliseconds.
- **Glowing Circular Overlay**: The top-center ring appears on desktop wake, shows Listening, Processing, and Responding, and hides when idle. The ring stays visible on the lockscreen.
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
| *"Alexa, system volume"* / *"Set system volume to 45 percent"* | Reads or adjusts the default PipeWire output | *"System volume is 45 percent."* |
| *"Alexa, mute my microphone"* / *"Is my mic muted?"* | Controls or checks the default PipeWire input | *"The microphone is muted."* |
| *"Alexa, Wi-Fi status"* / *"Bluetooth status"* | Checks radio or adapter power | *"Wi-Fi is on."* |
| *"Alexa, turn off Wi-Fi"* / *"Toggle Bluetooth"* | Prompts before changing radio power | *"Confirm turning Wi-Fi off?"* |
| *"Alexa, connect Wi-Fi to Home Office"* | Activates a saved NetworkManager profile after confirmation | *"Confirm connecting to Wi-Fi profile Home Office?"* |
| *"Alexa, connect Bluetooth Pixel Buds"* | Connects to an already paired device after confirmation | *"Confirm connecting to Bluetooth device Pixel Buds?"* |
| *"Alexa, read what I copied"* | Reads text from the clipboard using local speech on the unlocked desktop | Clipboard text |
| *"Alexa, look up what I copied"* | Checks the clipboard text for private data, then searches DuckDuckGo | Short answer |
| *"Alexa, open ChatGPT in Chrome"* | Opens ChatGPT, GitHub, YouTube, another known site, a domain, or an HTTP(S) URL in Google Chrome | *"Opening chatgpt.com in Chrome."* |

After opening a site, follow up with *"What about GitHub?"* to open another site in Chrome, or *"Open that page in Chrome"* to revisit a recent site.

### Chrome tabs

| Command | What Alexa does |
| :--- | :--- |
| *"Switch my tab to YouTube in Chrome"* | Switches to a matching tab already open in the selected Chrome window. If several match, say more of the title or give a tab number. |
| *"Switch to the second tab"* / *"Next tab"* / *"Previous tab"* | Selects a tab in the focused Chrome or Chromium window. |
| *"Which tab am I on?"* / *"List my tabs"* | Reports the current tab or the open tabs in that window. |
| *"Where can I close my current Chrome tab?"* | Points to the native X on that tab when Alexa can verify it. |
| *"Close the YouTube tab"* | Asks for confirmation, then closes the identified tab through its own control. Alexa leaves the last tab open to keep the window open. |
| *"Open a new tab in Chrome"* / *"Open GitHub in a new Chrome tab"* | Opens a blank tab or opens the named site in Chrome. |

Browser tab operations use Chrome or Chromium's native accessibility tree. For a tab behind other windows, focus its Chrome window, or name Chrome when there is only one Chrome window open.

The terminal client accepts the same desktop commands, for example `alexa read what I copied` prints the text. Use `alexa yes` or `alexa cancel` within ten seconds of a radio or connection prompt. These changes require the daemon. For a named connection, use the saved Wi-Fi profile name or the paired Bluetooth device name. Use `alexa unmute microphone` to restore voice pickup after muting the default microphone.

System audio uses `wpctl`, Wi-Fi uses `nmcli`, Bluetooth uses `bluetoothctl`, and clipboard reading uses `wl-paste` on Wayland or `xclip` on X11. Clipboard voice readback uses `espeak-ng` or `espeak`. Chrome commands use an installed `google-chrome-stable` or `google-chrome` binary.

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

## Live discussion notes

Say “Alexa, start taking notes” or run `alexa start taking notes`. Alexa keeps listening through pauses, formats the discussion into Markdown, and stops on “Alexa, stop taking notes” or `alexa stop taking notes`. Topics, decisions, questions, and action items are extracted locally.

The saved file is in `~/Documents/AlexaNotes`. The editor shows a separate live preview and catches up when its window is focused. If Alexa exits mid-session, the hidden `.live_discussion_*.md` file contains the last committed notes. Note text stays out of spoken status messages and the shared overlay feed.

## Android v1.01

The [Android build and verification guide](android/CONTEXT.md) covers the Compose app, shared Python core, offline models, exported notes, and Android-specific permissions.
