package com.minialexa.voice

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import java.util.Locale
import java.util.UUID

class AndroidTts(context: Context) {
    @Volatile private var ready = false
    @Volatile private var initialized = false
    @Volatile private var pendingText: String? = null
    @Volatile var speaking: Boolean = false
        private set
    private var lastUtterance: String? = null
    private val audio = context.getSystemService(AudioManager::class.java)
    private val attributes = AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build()
    private val focus = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
        .setAudioAttributes(attributes).setOnAudioFocusChangeListener {}.build()
    private val engine: TextToSpeech = TextToSpeech(context.applicationContext) { status ->
        ready = status == TextToSpeech.SUCCESS
        initialized = true
        val queued = pendingText
        pendingText = null
        speaking = false
        if (ready && queued != null) speak(queued)
    }

    init {
        engine.setAudioAttributes(attributes)
        engine.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(id: String) = Unit
            override fun onDone(id: String) { end(id) }
            @Deprecated("Android callback") override fun onError(id: String) { end(id) }
            override fun onStop(id: String, interrupted: Boolean) { end(id) }
        })
    }

    @Synchronized private fun end(id: String) {
        if (lastUtterance != id) return
        lastUtterance = null
        speaking = false
        runCatching { audio.abandonAudioFocusRequest(focus) }
    }

    @Synchronized fun speak(text: String) {
        if (text.isBlank()) return
        if (!ready) {
            if (!initialized) {
                pendingText = text
                speaking = true
            }
            return
        }
        val language = if (text.any { it in '\u0900'..'\u097F' }) "hi" else Locale.getDefault().language
        val voices = runCatching { engine.voices }.getOrNull().orEmpty()
        val local = voices.filter { !it.isNetworkConnectionRequired }
        val voice = local.firstOrNull { it.locale.language == language }
            ?: local.firstOrNull { it.locale.language == "en" }
            ?: return
        if (runCatching { engine.setVoice(voice) }.getOrNull() != TextToSpeech.SUCCESS) return
        val chunks = speechChunks(text, TextToSpeech.getMaxSpeechInputLength())
        val batch = UUID.randomUUID()
        val finalId = "$batch-${chunks.lastIndex}"
        lastUtterance = finalId
        runCatching { audio.requestAudioFocus(focus) }
        speaking = true
        chunks.forEachIndexed { index, chunk ->
            val mode = if (index == 0) TextToSpeech.QUEUE_FLUSH else TextToSpeech.QUEUE_ADD
            if (runCatching { engine.speak(chunk, mode, null, "$batch-$index") }.getOrNull() != TextToSpeech.SUCCESS) {
                runCatching { engine.stop() }
                end(finalId)
                return
            }
        }
    }
}

internal fun speechChunks(text: String, limit: Int): List<String> = buildList {
    require(limit >= 2)
    var start = 0
    while (start < text.length) {
        var end = minOf(start + limit, text.length)
        if (end < text.length) {
            val boundary = (end downTo (start + limit / 2)).firstOrNull { text[it].isWhitespace() }
            if (boundary != null) end = boundary
            else if (text[end].isLowSurrogate() && text[end - 1].isHighSurrogate()) end--
        }
        val chunk = text.substring(start, end).trim()
        if (chunk.isNotEmpty()) add(chunk)
        start = end
        while (start < text.length && text[start].isWhitespace()) start++
    }
}
