# Android v1.02 verification

The Gradle daemon and ADB could not open their local sockets in the workspace sandbox. The APK available in the build directory is v1.01. No v1.02 APK or device run was produced.

Android SDK 35 linked the manifest and resources. Kotlin 2.0.21 compiled the Android source against the cached SDK and libraries, with temporary stand-ins for the new ML Kit barcode and ONNX Runtime APIs. Nine JVM tests passed, including reminder notification formatting, screen text filtering, long speech replies, and speaker feature and similarity math. The full Python suite passed 446 tests. Two IPC tests could not bind Unix sockets in the sandbox.

The real dependency build, native linkage, and phone behavior still require the [build and device checks](CONTEXT.md). Owner verification on a device also requires packaging the compatible WeSpeaker model.
