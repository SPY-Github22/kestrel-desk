plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
    id("com.chaquo.python")
}

val textOnly = providers.gradleProperty("androidTextOnly").map(String::toBoolean).orElse(false)
val sharedPython = layout.buildDirectory.dir("generated/sharedPython")
val stageSharedPython by tasks.registering(Sync::class) {
    from(rootProject.file("../src")) {
        include("__init__.py", "core/*.py")
        exclude("core/ipc_server.py")
        into("src")
    }
    into(sharedPython)
}
val voiceModels = layout.buildDirectory.dir("generated/voiceModels")
val stageVoiceModels by tasks.registering(Sync::class) {
    from(rootProject.file("../models/vosk-model-small-en-us-0.15")) { into("vosk") }
    providers.gradleProperty("whisperModel").orNull?.let { model ->
        from(file(model)) { rename { "whisper-model.bin" } }
    }
    val speaker = providers.gradleProperty("speakerModel").orNull?.let { path ->
        file(path).also { require(it.isFile) { "Speaker model file does not exist: $path" } }
    }
        ?: rootProject.file("../models/speaker_embed.onnx").takeIf { it.isFile }
    if (speaker != null) from(speaker) { rename { "speaker_embed.onnx" } }
    into(voiceModels)
}

android {
    namespace = "com.minialexa"
    compileSdk = 35
    defaultConfig {
        applicationId = "com.minialexa"
        minSdk = 26
        targetSdk = 35
        versionCode = 102
        versionName = "1.02"
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
        ndk { abiFilters += listOf("arm64-v8a", "x86_64") }
        if (!textOnly.get()) {
            externalNativeBuild.cmake {
                arguments += "-DANDROID_STL=c++_shared"
                providers.gradleProperty("whisperSource").orNull?.let {
                    arguments += "-DWHISPER_SOURCE_DIR=$it"
                }
            }
        }
    }
    if (!textOnly.get()) {
        ndkVersion = "27.2.12479018"
        externalNativeBuild.cmake {
            path = file("src/main/cpp/CMakeLists.txt")
            version = "3.22.1"
        }
    }
    buildFeatures { compose = true }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    sourceSets.getByName("main").assets.srcDir(voiceModels)
    androidResources.noCompress += listOf("bin", "onnx")
    packaging.jniLibs.pickFirsts += "**/libc++_shared.so"
}

chaquopy {
    defaultConfig {
        version = "3.11"
        providers.gradleProperty("buildPython").orNull?.let { buildPython(it) }
        pip {
            install("requests==2.32.5")
            install("tzdata==2025.2")
        }
        pyc { src = false; pip = false }
    }
    sourceSets.getByName("main").srcDir(sharedPython)
}
tasks.configureEach {
    if (name != stageSharedPython.name && name.contains("Python")) dependsOn(stageSharedPython)
    if (name == "preBuild") dependsOn(stageVoiceModels)
}
kotlin { jvmToolchain(17) }

dependencies {
    implementation(platform("androidx.compose:compose-bom:2024.12.01"))
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("com.alphacephei:vosk-android:0.3.47@aar")
    implementation("net.java.dev.jna:jna:5.13.0@aar")
    implementation("com.google.mlkit:text-recognition:16.0.1")
    implementation("com.google.mlkit:barcode-scanning:17.3.0")
    implementation("com.microsoft.onnxruntime:onnxruntime-android:1.20.0")
    implementation("dev.rikka.shizuku:api:13.1.5")
    implementation("dev.rikka.shizuku:provider:13.1.5")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")
    androidTestImplementation("androidx.test.ext:junit:1.2.1")
    androidTestImplementation("androidx.test:runner:1.6.2")
}
