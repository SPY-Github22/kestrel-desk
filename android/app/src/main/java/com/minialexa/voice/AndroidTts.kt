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
    @Volatile private var pendingText: String? = null
    @Volatile var speaking: Boolean = false
        private set
    private val audio = context.getSystemService(AudioManager::class.java)
    private val attributes = AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build()
    private val focus = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
        .setAudioAttributes(attributes).setOnAudioFocusChangeListener {}.build()
    private val engine: TextToSpeech = TextToSpeech(context.applicationContext) { status ->
        ready = status == TextToSpeech.SUCCESS
        if (ready) {
            pendingText?.let { queued ->
                pendingText = null
                speak(queued)
            }
        }
    }

    init {
        engine.setAudioAttributes(attributes)
        engine.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(id: String) { speaking = true }
            override fun onDone(id: String) { end() }
            @Deprecated("Android callback") override fun onError(id: String) { end() }
            override fun onStop(id: String, interrupted: Boolean) { end() }
        })
    }

    private fun end() {
        speaking = false
        runCatching { audio.abandonAudioFocusRequest(focus) }
    }

    fun speak(text: String) {
        if (text.isBlank()) return
        if (!ready) {
            pendingText = text
            return
        }
        val language = if (text.any { it in '\u0900'..'\u097F' }) "hi" else Locale.getDefault().language
        val voices = runCatching { engine.voices }.getOrNull().orEmpty()
        val local = voices.filter { !it.isNetworkConnectionRequired }
        val voice = local.firstOrNull { it.locale.language == language }
            ?: local.firstOrNull { it.locale.language == "en" }
            ?: voices.firstOrNull { it.locale.language == language }
            ?: voices.firstOrNull { it.locale.language == "en" }
        if (voice != null) {
            runCatching { engine.voice = voice }
        } else {
            runCatching { engine.language = Locale.forLanguageTag(language) }
        }
        runCatching { audio.requestAudioFocus(focus) }
        speaking = true
        if (engine.speak(text, TextToSpeech.QUEUE_FLUSH, null, UUID.randomUUID().toString()) != TextToSpeech.SUCCESS) end()
    }
}
