fail: The Gradle daemon and ADB could not open their local sockets in the workspace sandbox. Dependency resolution also lacked Maven DNS access.

The cached Kotlin 2.0.21 compiler accepted the app source against Android SDK 35 and cached AndroidX libraries. Local stand-ins supplied the external Chaquopy, Vosk, and ML Kit signatures for that compiler check. Four JVM tests passed. Android resources and the manifest linked with SDK 35. The build, Whisper native linkage, Chaquopy runtime, permissions, and on-device behavior still need the [build and device checks](CONTEXT.md).
