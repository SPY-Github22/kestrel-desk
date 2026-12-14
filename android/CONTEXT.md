# Android v1.01 host

Builds Mini Alexa for Android 8+ using Compose, Chaquopy, and native Android services.

## Inputs

- Shared logic: [../src/core/CONTEXT.md](../src/core/CONTEXT.md)
- Bridge: [../src/core/android_bridge.py](../src/core/android_bridge.py)
- Package, SDK, ABI and model staging: [app/build.gradle.kts](app/build.gradle.kts)
- Components and requested permissions: [AndroidManifest.xml](app/src/main/AndroidManifest.xml)

## Process and outputs

1. The build packages the repository's Python core and the Vosk model when present in `../models/vosk-model-small-en-us-0.15`. A supplied Whisper model becomes an app asset.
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

Use `-PwhisperSource=/path/to/whisper.cpp` for a local v1.7.6 checkout. Use `-PandroidTextOnly=true` to omit the NDK build. The command bar and supported native actions still work in that build. The dashboard can use an installed Android on-device recognizer for individual commands on API 31+. Continuous microphone capture and live notes require the Whisper build and model. Start microphone capture from the visible dashboard. [Android microphone service restrictions](https://developer.android.com/develop/background-work/services/fgs/restrictions-bg-start).

## Android behavior

- Recent Android releases use the visible Wi-Fi panel and Bluetooth settings for protected power changes and connections. Named Bluetooth requests still resolve and recheck an already paired device. [Android Settings panels](https://developer.android.com/reference/android/provider/Settings.Panel)
- Clipboard access requires a focused Mini Alexa window. Only an explicit lookup may send a checked clipboard query to DuckDuckGo.
- Chrome tab actions use the accessible tab switcher for the foreground Chrome window. Tabs and close buttons must be identifiable on that screen. OCR is available for visual guidance on API 30+.
- The floating status panel sizes to its wrapped reply, up to four lines. Speech and the dashboard use the original reply.
- Timers persist and notify through Android alarms. Exact timing is available with the system's exact-alarm permission.
- Android manages other apps' windows. Multiple-window, close-window, and desktop geometry parity is unavailable. Adjacent launch depends on Android's split-screen support. Night Light and power profile requests open Settings. Linux hardware telemetry and Spotify-specific playlist operations have limited Android equivalents.
- Screen actions, Chrome tab controls, third-party media, offline voices, OEM-specific settings and live capture require device testing.

## Check

Run the Gradle JVM, APK, and connected instrumentation commands above, then exercise wake, confirm/cancel, Chrome tab targeting, timer notifications, the microphone foreground permission, and a notes session with the phone asleep and awake.

The current verification status is recorded in [check.md](check.md).
