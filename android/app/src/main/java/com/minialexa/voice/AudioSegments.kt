package com.minialexa.voice

import kotlin.math.sqrt

/** Bounded utterances with optional leading audio. Published buffers are immutable. */
class AudioSegments(
    private val sampleRate: Int = 16000,
    private val pauseSeconds: Double,
    private val limitSeconds: Int,
    private val includeSilence: Boolean,
) {
    private val threshold = 105.0
    private val limit = sampleRate * limitSeconds
    private val silenceLimit = (sampleRate * pauseSeconds).toInt()
    private val audio = ShortArray(limit)
    private val preRoll = ArrayDeque<ShortArray>()
    private var size = 0
    private var silence = 0
    private var heardSpeech = false

    fun accept(frame: ShortArray): ShortArray? {
        if (frame.isEmpty()) return null
        val rms = sqrt(frame.sumOf { it.toDouble() * it.toDouble() } / frame.size)
        val speech = rms >= threshold
        if (!includeSilence && size == 0 && !speech) {
            if (preRoll.size >= 2) preRoll.removeFirst()
            preRoll.addLast(frame)
            return null
        }
        if (speech && size == 0) {
            while (preRoll.isNotEmpty()) copy(preRoll.removeFirst())
        }
        copy(frame)
        heardSpeech = heardSpeech || speech
        silence = if (speech) 0 else silence + frame.size
        return if (size >= limit || (heardSpeech && silence >= silenceLimit)) finish() else null
    }

    private fun copy(frame: ShortArray) {
        val count = minOf(frame.size, limit - size)
        frame.copyInto(audio, size, 0, count)
        size += count
    }

    fun finish(): ShortArray {
        val result = if (heardSpeech) audio.copyOf(size) else ShortArray(0)
        size = 0
        silence = 0
        heardSpeech = false
        preRoll.clear()
        return result
    }
}

class ZeroPcmWatchdog(private val threshold: Int = 16) {
    private var zeroFrames = 0
    fun shouldRebind(pcm: ShortArray): Boolean {
        zeroFrames = if (pcm.any { it != 0.toShort() }) 0 else zeroFrames + 1
        if (zeroFrames < threshold) return false
        zeroFrames = 0
        return true
    }
}
