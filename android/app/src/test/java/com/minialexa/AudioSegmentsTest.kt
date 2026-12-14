package com.minialexa

import com.minialexa.voice.AudioSegments
import com.minialexa.voice.ZeroPcmWatchdog
import org.junit.Assert.*
import org.junit.Test

class AudioSegmentsTest {
    @Test fun pauseEmitsUtterance() {
        val segments = AudioSegments(sampleRate = 100, pauseSeconds = 1.1, limitSeconds = 12, includeSilence = false)
        assertNull(segments.accept(ShortArray(25) { 1500 }))
        repeat(4) { assertNull(segments.accept(ShortArray(25))) }
        assertEquals(150, segments.accept(ShortArray(25))!!.size)
    }

    @Test fun watchdogRebindsAfterConsecutiveZeros() {
        val watchdog = ZeroPcmWatchdog(2)
        assertFalse(watchdog.shouldRebind(ShortArray(10)))
        assertFalse(watchdog.shouldRebind(ShortArray(10) { 20 }))
        assertFalse(watchdog.shouldRebind(ShortArray(10)))
        assertTrue(watchdog.shouldRebind(ShortArray(10)))
    }
}
