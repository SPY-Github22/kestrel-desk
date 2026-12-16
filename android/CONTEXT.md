# Android v1.02 host

Builds Kestrel Desk for Android 8+ using Compose, Chaquopy, and native Android services.

## Inputs

- Shared logic: [../src/core/CONTEXT.md](../src/core/CONTEXT.md)
- Bridge: [../src/core/android_bridge.py](../src/core/android_bridge.py)
- Package, SDK, ABI and model staging: [app/build.gradle.kts](app/build.gradle.kts)
- Components and requested permissions: [AndroidManifest.xml](app/src/main/AndroidManifest.xml)

## Process and outputs

1. The build packages the repository's Python core, bundled text and barcode recognition, and the Vosk model when present in `../models/vosk-model-small-en-us-0.15`. Supplied Whisper and speaker models become app assets.
2. The native bridge dispatches typed intents. Android permission prompts and Settings panels govern operations that require system UI.
3. The microphone service splits and transcribes audio. Notes are written to the app's private `files/AlexaNotes` directory and can be exported to Documents or shared from the viewer.
4. `assembleDebug` writes `app/build/outputs/apk/debug/app-debug.apk`.

## Build

Use JDK 17, SDK platform 35, Gradle 8.10.2 via the wrapper, NDK 27.2.12479018, CMake 3.22.1, and Python 3.11 for Chaquopy's build interpreter. The first dependency build needs repository access. Use an official whisper.cpp model such as `ggml-tiny.en-q5_1.bin` for English or `ggml-base.bin` for multilingual use. [Chaquopy setup](https://chaquo.com/chaquopy/doc/16.1/android.html), [whisper.cpp Android reference](https://github.com/ggml-org/whisper.cpp/tree/master/examples/whisper.android), [Vosk models](https://alphacephei.com/vosk/models).

```bash
cd android
./gradlew -PbuildPython=/path/to/python3.11 -PwhisperModel=/path/to/ggml-base.bin assembleDebug testDebugUnitTest
./gradlew -PbuildPython=/path/to/python3.11 -PwhisperModel=/path/to/ggml-base.bin connectedDebugAndroidTest
```

Run `bash build-full-apk.sh` for the full Whisper build. Put the same WeSpeaker ONNX model used on desktop in `../models/speaker_embed.onnx` or pass its path as `SPEAKER_MODEL_PATH` to the build script. The Gradle equivalent is `-PspeakerModel=/path/to/speaker_embed.onnx`. The desktop model and checksum are listed in the [speaker setup section](../README.md#owner-only-voice-commands).

Use `-PwhisperSource=/path/to/whisper.cpp` for a local v1.7.6 checkout. Use `-PandroidTextOnly=true` to omit the NDK build. The command bar and supported native actions still work in that build. The dashboard can use an installed Android on-device recognizer for individual commands on API 31+ while speaker lock is off. Continuous microphone capture and live notes require the Whisper build and model.

## Android behavior

- Recent Android releases use the visible Wi-Fi panel and Bluetooth settings for protected power changes and connections. Named Bluetooth requests still resolve and recheck an already paired device. [Android Settings panels](https://developer.android.com/reference/android/provider/Settings.Panel)
- Add the **Kestrel Desk** Quick Settings tile or long-press the launcher icon and select **Toggle Voice**. Grant microphone access in Setup (where you can also customize your wake word; default is `hey kestrel`). The tile opens a brief start screen if Android requires a visible activity for microphone access. [Android microphone service restrictions](https://developer.android.com/develop/background-work/services/fgs/restrictions-bg-start)
- Clipboard reads require a focused Mini Alexa window. An explicit clipboard read can show labeled visible screen text when Android blocks access. **Paste what I copied** uses Android's paste action in an identifiable editable field. An explicit lookup can send a checked clipboard query to DuckDuckGo. [Android clipboard restrictions](https://developer.android.com/about/versions/10/privacy/changes#clipboard-data)
- Chrome tab actions use the accessible tab switcher for the foreground Chrome window. Tabs and close buttons must be identifiable on that screen. OCR is available for visual guidance on API 30+.
- Enable Mini Alexa accessibility for screen reading, recent window history, and Meet. Screen summaries and link checks run locally. Redirect preview makes a network request when explicitly requested. API 30+ supplies screenshot OCR and QR scanning on windows that allow capture. Android touch input has limited desktop pointer equivalents.
- With a Meet code copied, start the complete Meet command while Mini Alexa is focused. Mini Alexa reads the code and verifies the lobby in Chrome. A standalone join asks for confirmation. Both the standalone and the complete join check that the microphone and camera are off before entering.
- The floating status panel sizes to its wrapped reply, up to four lines. The dashboard keeps the full reply. Speech uses installed offline Android voices.
- Reminders and timers persist and notify through Android alarms. Exact timing requires the system's exact-alarm permission. Reminders restore after a reboot. Allow notifications for delivery when the device is locked or idle.
- With the speaker model installed, **Setup** offers biometric or device credential verification before recording five phrases or importing a desktop `owner_voiceprint.npz`. Imports require the same model. A successful setup saves a read-only voiceprint in app storage. **Don't listen to others** enables speaker verification. **Stop overall** stops voice capture. Use **Unlock voices** in Setup to clear speaker lock or use the tile to resume voice capture after stopping.
- Android manages other apps' windows. Multiple-window, close-window, and desktop geometry parity is unavailable. Adjacent launch depends on Android's split-screen support. Night Light and power profile requests open Settings. Linux hardware telemetry and Spotify-specific playlist operations have limited Android equivalents.
- Screen actions, Chrome tab controls, third-party media, offline voices, OEM-specific settings and live capture require device testing.

## Check

Run the Gradle JVM, APK, and connected instrumentation commands above. Install the resulting APK and check the tile and launcher shortcut, a one-minute reminder and duplicate cancellation, QR scanning and link confirmation, and a Chrome Meet lobby. Test both the enrolled and a second voice with speaker lock active, then say **Stop overall** and verify local recovery. Exercise wake, Chrome tab targeting and a notes session with the phone asleep and awake.

The current verification status is recorded in [check.md](check.md).
