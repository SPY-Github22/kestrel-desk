package com.minialexa.voice

import android.content.Context
import java.io.Closeable
import java.io.File

class WhisperEngine(context: Context) : Closeable {
    private var handle = 0L
    var errorDetail: String? = null
        private set

    init {
        if (!libraryLoaded) {
            errorDetail = loadError ?: "Native Whisper library failed to load."
        } else {
            val model = File(context.filesDir, "models/whisper-model.bin")
            if (!model.isFile) {
                runCatching {
                    model.parentFile?.mkdirs()
                    val staged = File(model.parentFile, ".whisper-model.tmp")
                    try {
                        context.assets.open("whisper-model.bin").use { input ->
                            staged.outputStream().use { output -> input.copyTo(output); output.fd.sync() }
                        }
                        check(staged.renameTo(model)) { "Failed to rename staged Whisper model." }
                    } finally { staged.delete() }
                }.onFailure { err ->
                    errorDetail = "Model extract failed: ${err.message ?: err.javaClass.simpleName}"
                }
            }
            if (model.isFile) {
                handle = openModel(model.absolutePath)
                if (handle == 0L && errorDetail == null) {
                    errorDetail = "openModel returned null for ${model.length()} bytes."
                }
            } else if (errorDetail == null) {
                errorDetail = "whisper-model.bin missing from app storage."
            }
        }
    }

    val available get() = handle != 0L
    @Synchronized fun transcribe(pcm: ShortArray, prompt: String): String =
        if (available) decodeAudio(handle, pcm, prompt.toByteArray())?.decodeToString()?.trim().orEmpty() else ""

    @Synchronized override fun close() {
        if (available) closeModel(handle)
        handle = 0
    }

    private external fun openModel(path: String): Long
    private external fun decodeAudio(handle: Long, data: ShortArray, prompt: ByteArray): ByteArray?
    private external fun closeModel(handle: Long)

    companion object {
        private var loadError: String? = null
        private val libraryLoaded = runCatching {
            runCatching { System.loadLibrary("omp") }
            System.loadLibrary("minialexa_whisper")
            true
        }.getOrElse { err ->
            loadError = "Native load failed: ${err.message ?: err.javaClass.simpleName}"
            false
        }
    }
}
