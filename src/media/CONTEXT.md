# Media Subsystem — Spotify MPRIS 2.0

## Purpose
Controls Spotify playback, track queries, volume, playlists, and YouTube/Spotify search resolution via D-Bus MPRIS 2.0.

## Modules
- `spotify_controller.py` — `SpotifyController`, `TrackInfo`

## Check
```bash
.venv/bin/python -m py_compile src/media/*.py && .venv/bin/pytest -q tests/media/
```
