package com.minialexa.voice

import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.ln
import kotlin.math.log10
import kotlin.math.min
import kotlin.math.sin
import kotlin.math.sqrt

internal object SpeakerFeatures {
    const val RATE = 16_000
    const val BINS = 80
    private const val FRAME = 400
    private const val STEP = 160
    private const val FFT = 512

    private val window = DoubleArray(FRAME) { 0.54 - 0.46 * cos(2 * PI * it / (FRAME - 1)) }
    private val reversed = IntArray(FFT) { Integer.reverse(it) ushr (32 - 9) }
    private val cosines = DoubleArray(FFT / 2) { cos(-2 * PI * it / FFT) }
    private val sines = DoubleArray(FFT / 2) { sin(-2 * PI * it / FFT) }
    private val filters = Array(FFT / 2 + 1) { frequency ->
        fun mel(hz: Double) = 1127 * ln(1 + hz / 700)
        val low = mel(20.0)
        val width = (mel(RATE / 2.0) - low) / (BINS + 1)
        val bin = (mel(frequency * RATE.toDouble() / FFT) - low) / width
        DoubleArray(BINS) { i -> (1 - abs(bin - i - 1)).coerceAtLeast(0.0) }
    }

    private data class Speech(val first: Int, val end: Int, val duration: Double, val snr: Double)

    private fun speech(pcm: ShortArray): Speech {
        val block = RATE / 50
        require(pcm.size / block >= 20) { "The clip is too short." }
        val rms = DoubleArray(pcm.size / block) { index ->
            val first = index * block
            var sum = 0.0
            var squares = 0.0
            for (sample in first until first + block) {
                val value = pcm[sample].toDouble()
                sum += value
                squares += value * value
            }
            sqrt((squares / block - (sum / block) * (sum / block)).coerceAtLeast(0.0))
        }
        val ordered = rms.sortedArray()
        val quiet = ordered[((ordered.size - 1) * 0.20).toInt()].coerceAtLeast(1.0)
        val loud = ordered[((ordered.size - 1) * 0.90).toInt()].coerceAtLeast(1.0)
        val voiced = rms.indices.filter { rms[it] >= maxOf(100.0, loud * 0.12) }
        require(voiced.size >= 20) { "The clip is too quiet or has too little speech." }
        return Speech(maxOf(0, voiced.first() - 2) * block, min(pcm.size, (voiced.last() + 3) * block),
            voiced.size * block.toDouble() / RATE, 20 * log10(loud / quiet))
    }

    fun requireEnrollmentQuality(pcm: ShortArray) {
        require(pcm.count { abs(it.toInt()) >= 32760 } <= pcm.size * 0.005) { "The microphone clipped. Move back." }
        val voiced = speech(pcm)
        require(voiced.duration >= 0.8) { "Speak for at least a second." }
        require(voiced.snr >= 12) { "Try again in a quieter room." }
    }

    fun logMel(pcm: ShortArray): FloatArray {
        val voiced = speech(pcm)
        val count = 1 + (voiced.end - voiced.first - FRAME) / STEP
        val features = FloatArray(count * BINS)
        val means = DoubleArray(BINS)
        val real = DoubleArray(FFT)
        val imaginary = DoubleArray(FFT)
        val energies = DoubleArray(BINS)
        repeat(count) { row ->
            val start = voiced.first + row * STEP
            val mean = (start until start + FRAME).sumOf { pcm[it].toDouble() } / FRAME
            real.fill(0.0)
            imaginary.fill(0.0)
            energies.fill(0.0)
            repeat(FRAME) { i ->
                val sample = pcm[start + i] - mean
                val previous = if (i == 0) sample else pcm[start + i - 1] - mean
                real[reversed[i]] = (sample - 0.97 * previous) * window[i]
            }
            var length = 2
            while (length <= FFT) {
                val half = length / 2
                for (startBin in 0 until FFT step length) for (n in 0 until half) {
                    val idx = n * FFT / length
                    val left = startBin + n
                    val right = left + half
                    val re = cosines[idx] * real[right] - sines[idx] * imaginary[right]
                    val im = cosines[idx] * imaginary[right] + sines[idx] * real[right]
                    real[right] = real[left] - re
                    imaginary[right] = imaginary[left] - im
                    real[left] += re
                    imaginary[left] += im
                }
                length *= 2
            }
            for (frequency in filters.indices) {
                val power = real[frequency] * real[frequency] + imaginary[frequency] * imaginary[frequency]
                for (bin in 0 until BINS) energies[bin] += power * filters[frequency][bin]
            }
            for (bin in 0 until BINS) {
                val value = ln(energies[bin].coerceAtLeast(1.1920928955078125e-7))
                features[row * BINS + bin] = value.toFloat()
                means[bin] += value
            }
        }
        for (i in features.indices) features[i] = (features[i] - means[i % BINS] / count).toFloat()
        return features
    }

    fun normalize(vector: FloatArray): FloatArray {
        require(vector.isNotEmpty() && vector.all(Float::isFinite)) { "Invalid speaker embedding." }
        val norm = sqrt(vector.sumOf { it.toDouble() * it })
        require(norm > 1e-8) { "Invalid speaker embedding." }
        return FloatArray(vector.size) { (vector[it] / norm).toFloat() }
    }

    fun cosine(first: FloatArray, second: FloatArray): Double {
        require(first.size == second.size)
        val a = normalize(first)
        val b = normalize(second)
        return a.indices.sumOf { a[it].toDouble() * b[it] }.coerceIn(-1.0, 1.0)
    }

    fun enrollment(samples: List<FloatArray>): FloatArray {
        require(samples.size == 5 && samples.map { it.size }.distinct().size == 1)
        val normalized = samples.map(::normalize)
        val sum = FloatArray(normalized.first().size) { index -> normalized.sumOf { it[index].toDouble() }.toFloat() }
        require(normalized.all { member ->
            cosine(member, FloatArray(sum.size) { sum[it] - member[it] }) >= 0.72
        }) { "The five phrases did not match consistently. Record them again." }
        return normalize(sum)
    }
}
