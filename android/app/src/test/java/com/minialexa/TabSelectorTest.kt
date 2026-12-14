package com.minialexa

import com.minialexa.vision.TabSelector
import org.junit.Assert.assertEquals
import org.junit.Test

class TabSelectorTest {
    @Test fun duplicateTitlesStayAmbiguousAndExactTitleWins() {
        val titles = listOf("News — YouTube", "Music — YouTube", "GitHub")
        assertEquals(listOf(0, 1), TabSelector.matches(titles, "You Tube", null))
        assertEquals(listOf(2), TabSelector.matches(titles, "github", null))
        assertEquals(listOf(1), TabSelector.matches(titles, "second", null))
        assertEquals(emptyList<Int>(), TabSelector.matches(titles, "number five", null))
    }

    @Test fun navigationUsesConfirmedCurrentTabAndWraps() {
        val titles = listOf("A", "B", "C")
        assertEquals(listOf(2), TabSelector.matches(titles, "previous", 0))
        assertEquals(listOf(0), TabSelector.matches(titles, "next", 2))
        assertEquals(emptyList<Int>(), TabSelector.matches(titles, "current", null))
    }
}
