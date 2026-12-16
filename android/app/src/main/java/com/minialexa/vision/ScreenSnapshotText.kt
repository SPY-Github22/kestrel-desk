package com.minialexa.vision

import java.util.Locale

internal fun cleanScreenLabels(lines: Iterable<String>, limit: Int = 160): List<String> {
    val seen = mutableSetOf<String>()
    val spaces = Regex("\\s+")
    return lines.asSequence().map { it.replace(spaces, " ").trim().take(500) }
        .filter { it.length >= 2 && it.any(Char::isLetterOrDigit) && seen.add(it.lowercase(Locale.ROOT)) }
        .take(limit).toList()
}
