package com.minialexa

import com.minialexa.bridge.AlexaRuntime
import com.minialexa.system.formatReminderNotification
import com.minialexa.voice.AlexaForegroundService
import com.minialexa.vision.cleanScreenLabels
import com.minialexa.voice.SpeakerFeatures
import com.minialexa.voice.speechChunks
import kotlin.math.PI
import kotlin.math.sin
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class AndroidParityTest {
    @Test fun reminderNotificationFormatsSingleOverdueAndGroupedAlerts() {
        val single = formatReminderNotification(listOf("Call Nina"), missed = false)
        assertEquals("Reminder", single.title)
        assertEquals("Reminder. Call Nina.", single.speech)
        val grouped = formatReminderNotification(listOf("Take keys", "Call Mom?"), missed = true)
        assertEquals("Missed reminders", grouped.title)
        assertEquals("Take keys\nCall Mom?", grouped.body)
        assertEquals("Missed reminders. Take keys. Call Mom?", grouped.speech)
    }

    @Test fun screenLabelsKeepUniqueReadableLinesInSourceOrder() {
        assertEquals(listOf("Build failed", "Retry", "https://example.com"), cleanScreenLabels(listOf(
            "  Build\tfailed ", "BUILD FAILED", "!", "   ", "Retry", "https://example.com", "Open details",
        ), limit = 3))
        assertEquals(500, cleanScreenLabels(listOf("a".repeat(700))).single().length)
    }

    @Test fun longRepliesBreakOnWhitespaceWithoutSplittingUnicode() {
        assertEquals(listOf("Read this", "long reply"), speechChunks("Read this long reply", 10))
        assertEquals(listOf("abc", "😀d"), speechChunks("abc😀d", 4))
    }

    @Test fun cosineAndEnrollmentSeparateDissimilarProfiles() {
        val owner = floatArrayOf(3f, 4f)
        val other = floatArrayOf(-4f, 3f)
        assertEquals(1.0, SpeakerFeatures.cosine(owner, floatArrayOf(6f, 8f)), 1e-6)
        assertEquals(0.0, SpeakerFeatures.cosine(owner, other), 1e-6)
        assertEquals(-1.0, SpeakerFeatures.cosine(owner, floatArrayOf(-3f, -4f)), 1e-6)
        val voiceprint = SpeakerFeatures.enrollment(List(5) { owner })
        assertEquals(1.0, SpeakerFeatures.cosine(owner, voiceprint), 1e-6)
        assertThrows(IllegalArgumentException::class.java) {
            SpeakerFeatures.enrollment(List(4) { owner } + listOf(other))
        }
        assertThrows(IllegalArgumentException::class.java) {
            SpeakerFeatures.normalize(floatArrayOf(0f, Float.NaN))
        }
    }

    @Test fun kotlinSpeakerFrontendMatchesDesktopLogMelAndRejectsSilence() {
        val pcm = ShortArray(24_000) { i ->
            if (i in 4000 until 19_000) (1400 * sin(2 * PI * i / 61) + 2500 * sin(2 * PI * i / 37)).toInt().toShort()
            else 0
        }
        assertThrows(IllegalArgumentException::class.java) { SpeakerFeatures.logMel(ShortArray(16_000)) }
        SpeakerFeatures.requireEnrollmentQuality(pcm)
        val features = SpeakerFeatures.logMel(pcm)
        assertEquals(8160, features.size)
        assertTrue(features.all(Float::isFinite))
        assertEquals(-24.971167, features[3].toDouble(), 0.01)
        assertEquals(-32.761963, features[89].toDouble(), 0.01)
        assertEquals(5.527291, features[4 * 80 + 11].toDouble(), 0.01)
        assertEquals(0.715356, features[9 * 80 + 23].toDouble(), 0.01)
        assertEquals(0.0, (0 until features.size / 80).sumOf { features[it * 80 + 23].toDouble() }, 1e-4)
    }

    @Test fun wakePhraseBuildersNormalizeAndExpand() {
        assertEquals("hey kestrel", AlexaRuntime.normalizeWakeWord("   "))
        assertEquals("hey kestrel", AlexaRuntime.normalizeWakeWord("Hey   Kestrel"))
        assertEquals(setOf("hey kestrel", "kestrel"), AlexaForegroundService.buildWakePhrases("hey kestrel"))
        assertEquals(setOf("alexa", "hey alexa"), AlexaForegroundService.buildWakePhrases("Alexa"))
        assertEquals("Hey Kestrel", AlexaForegroundService.formatWakeLabel("hey kestrel"))
        assertEquals("[\"hey kestrel\",\"kestrel\",\"[unk]\"]", AlexaForegroundService.buildWakeGrammarJson(setOf("hey kestrel", "kestrel")))
    }
}
