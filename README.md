# Kestrel Desk

**Zero-LLM, CPU-first voice & screen assistant for KDE Plasma Wayland (+ Android).**

Kestrel Desk listens for voice commands (default wake word: `"hey kestrel"`, customizable during setup) even while your screen is locked (`KScreenLocker`), controls Spotify, PipeWire audio, NetworkManager Wi-Fi, BlueZ Bluetooth, and Chrome tabs, points at UI elements with a 60 FPS Wayland ray, and pairs with an Android companion app—without loading a single LLM into GPU VRAM.

## Why Zero-LLM?

- **0 MB GPU VRAM / Offline by Default:** Powered by offline Vosk + Whisper STT, deterministic NLU, TF-IDF matching, and offline Piper neural TTS (`en_US-amy-medium`, with `espeak-ng` fallback). No API keys required. *(Optional online `edge-tts` and read-only DuckDuckGo lookups are opt-in/explicit.)*
- **Lockscreen Persistent:** Keeps receiving microphone audio and controlling MPRIS media/system state while `KScreenLocker` is active.
- **3-Tier Screen Vision:** Locates UI targets via KWin geometry → AT-SPI2 accessibility tree → Tesseract OCR, guiding you with a click-through 60 FPS pointer ray.
- **Read-Back Safety Gates:** UI clicks, tab/window closes, radio toggles, and Google Meet joins require explicit spoken or CLI confirmation before executing.

## Demo

![Kestrel Desk Demo](assets/demo.gif)

### Screenshots

| Glowing Ring & Status | 60 FPS Pointer Ray (Chrome Tab Close) |
| :---: | :---: |
| ![Glowing Ring](assets/demo_ring.png) | ![60 FPS Pointer Ray](assets/demo_pointer_ray.png) |

| System Radio Overlay | Chrome Tab Safety Guard |
| :---: | :---: |
| ![Status Overlay](assets/demo_bluetooth.png) | ![Chrome Tab Guard](assets/demo_tabs.png) |

---

## Features
- **Zero LLM / 100% Local**: No API keys required, no local LLM heavy compute.
- **Wake Word Detection**: Low-CPU keyword spotting (defaults to `"Hey Kestrel"`, customizable during `./setup.sh` to any English word such as `"alexa"` or `"jarvis"`).
- **Acoustic STT**: Offline Vosk speech recognizer captures and transcribes spoken commands in milliseconds.
- **Glowing Circular Overlay**: The top-center ring appears on desktop wake, shows Listening, Processing, and Responding, and hides when idle. The ring stays visible on the lockscreen.
- **Spoken Voice Feedback**: Responds aloud (`"Playing Bohemian Rhapsody"`, `"Volume 70 percent"`, `"Muted"`, etc.) via offline `espeak-ng`.
- **Native Spotify & PipeWire Integration**: Controls playback directly via MPRIS 2.0 D-Bus and system volume via PipeWire (`wpctl`).
- **Lockscreen Persistent**: Continues receiving microphone audio and manipulating MPRIS media controls while KScreenLocker is active.

---

## Spoken Commands Cheat Sheet

| Voice Command | Action | Spoken Response |
| :--- | :--- | :--- |
| *"Hey Kestrel, play Bohemian Rhapsody"* | Searches & plays song on Spotify | *"Playing Bohemian Rhapsody"* |
| *"Hey Kestrel, put on Starboy"* | Searches & plays track | *"Playing Starboy"* |
| *"Hey Kestrel, pause"* / *"Stop"* | Pauses Spotify playback | *"Paused"* |
| *"Hey Kestrel, resume"* / *"Play"* | Resumes Spotify playback | *"Resuming Spotify"* |
| *"Hey Kestrel, next"* / *"Skip"* | Skips to the next track | *"Next track"* |
| *"Hey Kestrel, previous"* / *"Back"* | Skips to the previous track | *"Previous track"* |
| *"Hey Kestrel, volume up"* (or *"louder"*) | Increases volume (+5% or custom step) | *"Volume 75 percent"* |
| *"Hey Kestrel, volume down"* (or *"quieter"*) | Decreases volume (-5% or custom step) | *"Volume 65 percent"* |
| *"Hey Kestrel, set volume to 50 percent"* | Sets volume to exact level (0–100%) | *"Volume 50 percent"* |
| *"Hey Kestrel, mute"* / *"Silence"* | Mutes system audio sink | *"Muted"* |
| *"Hey Kestrel, unmute"* | Unmutes system audio sink | *"Unmuted"* |
| *"Hey Kestrel, what's playing?"* | Queries active track metadata | *"Now playing <Title> by <Artist>"* |
| *"Hey Kestrel, system volume"* / *"Set system volume to 45 percent"* | Reads or adjusts the default PipeWire output | *"System volume is 45 percent."* |
| *"Hey Kestrel, mute my microphone"* / *"Is my mic muted?"* | Controls or checks the default PipeWire input | *"The microphone is muted."* |
| *"Hey Kestrel, Wi-Fi status"* / *"Bluetooth status"* | Checks radio or adapter power | *"Wi-Fi is on."* |
| *"Hey Kestrel, turn off Wi-Fi"* / *"Toggle Bluetooth"* | Prompts before changing radio power | *"Confirm turning Wi-Fi off?"* |
| *"Hey Kestrel, connect Wi-Fi to Home Office"* | Activates a saved NetworkManager profile after confirmation | *"Confirm connecting to Wi-Fi profile Home Office?"* |
| *"Hey Kestrel, connect Bluetooth Pixel Buds"* | Connects to an already paired device after confirmation | *"Confirm connecting to Bluetooth device Pixel Buds?"* |
| *"Hey Kestrel, read what I copied"* | Reads text from the clipboard using local speech on the unlocked desktop | Clipboard text |
| *"Hey Kestrel, look up what I copied"* | Checks the clipboard text for private data, then searches DuckDuckGo | Short answer |
| *"Hey Kestrel, open ChatGPT in Chrome"* | Opens ChatGPT, GitHub, YouTube, another known site, a domain, or an HTTP(S) URL in Google Chrome | *"Opening chatgpt.com in Chrome."* |

After opening a site, follow up with *"What about GitHub?"* to open another site in Chrome, or *"Open that page in Chrome"* to revisit a recent site.

### Chrome tabs

| Command | What Kestrel does |
| :--- | :--- |
| *"Switch my tab to YouTube in Chrome"* | Switches to a matching tab already open in the selected Chrome window. If several match, say more of the title or give a tab number. |
| *"Switch to the second tab"* / *"Next tab"* / *"Previous tab"* | Selects a tab in the focused Chrome or Chromium window. |
| *"Which tab am I on?"* / *"List my tabs"* | Reports the current tab or the open tabs in that window. |
| *"Where can I close my current Chrome tab?"* | Points to the native X on that tab when Kestrel can verify it. |
| *"Close the YouTube tab"* | Asks for confirmation, then closes the identified tab through its own control. Kestrel leaves the last tab open to keep the window open. |
| *"Open a new tab in Chrome"* / *"Open GitHub in a new Chrome tab"* | Opens a blank tab or opens the named site in Chrome. |

Browser tab operations use Chrome or Chromium's native accessibility tree. For a tab behind other windows, focus its Chrome window, or name Chrome when there is only one Chrome window open.

### Reminders and Google Meet

- Say “Remind me at 5 pm to call Mom”, “Remind me in 30 minutes to check the build”, or “Remind me on Monday at 10 am to send the report”. Use “What are my reminders?” to get their labels and numbers, and “Cancel reminder 2” to remove one. Reminders persist across restarts. Kestrel groups reminders missed in the past 24 hours when the daemon starts.
- “Open Gmail”, “Open Google Calendar”, and “Open Google Meet” launch their websites in Chrome. Direct shortcuts also cover Drive, Docs, Sheets, LinkedIn, Notion, WhatsApp Web, Discord, Amazon, and Stack Overflow.
- Copy a Meet code or link, then say “Open Google Meet, paste copied code and join the meeting after turning off mic and cam”. Kestrel checks the active Meet page, opens the lobby, and verifies both devices are off before joining. “Join the meeting” on its own asks for confirmation. [Google Meet screen-reader controls](https://support.google.com/meet/answer/15738543)

Kestrel reads back a target before acting on requests such as “click it”, “open that link”, or “join it”. Say “yes” or “cancel”, or use `kestrel yes` or `kestrel cancel`. If several reminders, Chrome tabs, or windows match, reply with the title, the time, or “the first one”. Giving the exact number of a reminder cancels it immediately.

### Owner-only voice commands

> **Lockscreen Security Notice:** By default, **anyone near your locked laptop can speak commands** because owner-only voice verification is off until you enroll a voiceprint and enable the lock.

Save the [WeSpeaker ResNet34 ONNX model](https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34/blob/main/voxceleb_resnet34.onnx) as `models/speaker_embed.onnx`. Its SHA-256 is `9fea6516d7ad6bf0a76c7689f5a49b65d330fad6dde96c91bb4435ffbfe056a1`. The speaker feature uses `onnxruntime`, `numpy`, `scipy`, and `sounddevice` from the virtual environment.

Run enrollment yourself from a terminal and read the five displayed phrases in your normal voice.

```bash
.venv/bin/python -m src.voice.enroll_voice
```

Enrollment keeps audio in memory and writes a read-only embedding to `~/.local/share/mini-alexa/owner_voiceprint.npz`, or the corresponding `XDG_DATA_HOME` location. Voiceprints are tied to the selected model.

Say “Only listen to me” to enable the lock and “You can listen to others now” to disable it. With the lock enabled, the second command also requires a matching voice. From the terminal, `kestrel "listen to everyone again"` always provides a recovery path. “Stop overall” pauses wake listening for everyone. Resume with the tray toggle or `kestrel "turn on"`.

The terminal client accepts the same desktop commands, for example `kestrel read what I copied` prints the text. Use `kestrel yes` or `kestrel cancel` within ten seconds of a radio or connection prompt. These changes require the daemon. For a named connection, use the saved Wi-Fi profile name or the paired Bluetooth device name. Use `kestrel unmute microphone` to restore voice pickup after muting the default microphone.

System audio uses `wpctl`, Wi-Fi uses `nmcli`, Bluetooth uses `bluetoothctl`, and clipboard reading uses `wl-paste` on Wayland or `xclip` on X11. Clipboard voice readback uses `espeak-ng` or `espeak`. Chrome commands use an installed `google-chrome-stable` or `google-chrome` binary.

---

## Quick Start

### 1. Guided Setup (Recommended)
Install system packages for audio, speech, OCR, and accessibility (package names vary slightly by distro):
- `espeak-ng`, `mpv`, `tesseract`, `wireplumber` (`wpctl`), `networkmanager` (`nmcli`), `bluez` (`bluetoothctl`), `wl-clipboard` (`wl-paste`), and `at-spi2-core` / `gobject-introspection` (for `PyGObject`).

Clone the repo and run `./setup.sh` — it creates `.venv`, installs `requirements.txt`, downloads the offline Vosk + Piper voice models, and lets you choose your own wake word (defaulting to `hey kestrel`):
```bash
git clone https://github.com/SPY-Github22/kestrel-desk.git
cd kestrel-desk
./setup.sh
```

Or pass a custom wake word non-interactively:
```bash
./setup.sh --wake-word kestrel
```

You can change `"wake_word"` anytime in `config.json`. **Note:** Because wake-word spotting uses the offline English Vosk vocabulary, only correctly spelled English words (e.g., `alexa`, `kestrel`, `jarvis`, `computer`) will trigger—made-up words or typos won't be recognized. *(Optional)* To opt into Microsoft Edge neural TTS (`en-US-AriaNeural`), install `edge-tts` in `.venv` and set `"use_neural_tts": true` in `config.json`.

### 2. Run Directly in Terminal
```bash
./start.sh
```

Optional CLI flags:
- `--headless`: Run without the circular GUI overlay (audio & TTS only).
- `--no-tts`: Disable spoken voice responses.
- `--debug`: Enable verbose diagnostic logging.

### 3. Run as a Systemd Background Service
To have Kestrel Desk run automatically on login and stay active across lockscreens:

```bash
mkdir -p ~/.config/systemd/user
sed "s|%h/kestrel-desk|$PWD|g" kestrel-desk.service > ~/.config/systemd/user/kestrel-desk.service
systemctl --user daemon-reload
systemctl --user enable --now kestrel-desk.service
```

To check service logs:
```bash
journalctl --user -u kestrel-desk.service -f
```

---

## Kestrel Link

Set `"link_enabled": true` in the desktop `config.json`, install the dependencies for your platform, and restart Kestrel Desk. The desktop uses TCP 8765 for mutually authenticated TLS 1.3 and TCP 8766 for receiving pairing requests. Both ports are configurable together through `link_port`. Use `link_bind` to limit the interfaces that listen. Commands require a paired device.

1. Run `kestrel pair` on the computer. Use `kestrel pair host <address>` if the phone needs a specific LAN address. If `qrencode` is installed, the CLI also displays the invitation as a QR code.
2. In Android **Setup → Kestrel Link**, scan the QR code or paste the full invitation. Kestrel Link on Android requires Android 10 or later.
3. Run `kestrel pair pending` and compare the fingerprint with the one shown on the phone. Approve it with `kestrel pair approve <fingerprint>`. To pair another computer, repeat the process on that computer.
4. For cellular or other non-local access, install and connect your private Tailscale or WireGuard network on both devices and enter the computer's **Mesh host or IP** in Android Setup.

Try “On my laptop, open VS Code,” “check my phone battery,” or “when my work laptop comes online, before 7 PM, open VS Code.” Use the name shown in Setup when several paired computers match. Saved routines can assign each step to a device, for example “on my laptop, open VS Code, then on my phone, set a timer for 25 minutes.”

- `kestrel link status` shows the desktop's peers and connection paths.
- `kestrel link tasks` shows local pending and recent tasks. From another computer paired with the same phone, use `kestrel link tasks on phone` to inspect the phone's queue.
- Say “cancel queued task 3” or “approve queued task 3.” Sensitive steps ask for fresh confirmation when ready to run.
- Use `kestrel link audit` to inspect action names and outcomes. Clipboard and note content stays out of the audit.
- Say “Kestrel, lock down link” to suspend linked actions. You can also use `kestrel link pause`, the desktop tray, or the phone's foreground notification. Use `kestrel link resume` or Android Setup to resume.

Remote actions use a receiver-side allowlist. The desktop `link_actions` config can restrict it further, and Android Setup provides controls for sharing content, opening apps, and locking the screen. Shell commands are local-only. Open Kestrel Desk on the phone before sending its clipboard. “Send my live notes to my laptop” saves a Markdown copy on the receiver. “Continue this on my laptop” shares the last link Kestrel read.

## Running the Automated Test Suite
```bash
.venv/bin/pytest -v
```

## Live discussion notes

Say “Hey Kestrel, start taking notes” or run `kestrel start taking notes`. Kestrel keeps listening through pauses, formats the discussion into Markdown, and stops on “Hey Kestrel, stop taking notes” or `kestrel stop taking notes`. Topics, decisions, questions, and action items are extracted locally.

The saved file is in `~/Documents/AlexaNotes`. The editor shows a separate live preview and catches up when its window is focused. If Kestrel exits mid-session, the hidden `.live_discussion_*.md` file contains the last committed notes. Note text stays out of spoken status messages and the shared overlay feed.

## Android v1.02

The [Android build and verification guide](android/CONTEXT.md) covers the Compose app, shared Python core, offline models, exported notes, and Android-specific permissions.
