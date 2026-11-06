# Mini Alexa Lockscreen

A lightweight, local voice-controlled background service for KDE Plasma on Linux that listens for voice commands even when the lockscreen is active, controlling Spotify playback, track selection, and audio volume.

## Key Principles
- **Zero LLMs**: Strictly relies on acoustic voice detection (wake word) and speech-to-text models with deterministic intent parsing.
- **Lockscreen Persistent**: Runs as a background service/daemon that continues receiving microphone input and interacting with MPRIS D-Bus while the screen is locked.
- **PipeWire / MPRIS Native**: Directly manipulates Spotify playback via the Linux MPRIS 2.0 D-Bus interface and system volume via PipeWire (`wpctl`).
