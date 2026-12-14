package com.minialexa.vision

internal object TabSelector {
    private val numbered = listOf("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
    private val ordinals = listOf("zero", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth")

    fun matches(titles: List<String>, selector: String, current: Int?): List<Int> {
        if (titles.isEmpty()) return emptyList()
        val name = selector.trim().lowercase()
        if (name == "current") return listOfNotNull(current)
        if (name == "last") return listOf(titles.lastIndex)
        if (name in setOf("next", "previous", "prior")) {
            return current?.let { listOf(Math.floorMod(it + if (name == "next") 1 else -1, titles.size)) }.orEmpty()
        }
        val number = name.removePrefix("number ")
        val position = number.toIntOrNull() ?: numbered.indexOf(number).takeIf { it >= 0 }
            ?: ordinals.indexOf(number).takeIf { it >= 0 }
        if (position != null) return if (position in 1..titles.size) listOf(position - 1) else emptyList()
        fun normalize(text: String) = text.lowercase().replace(Regex("[^\\p{L}\\p{N}]+"), " ").trim()
            .replace(Regex("\\byou tube\\b"), "youtube").replace(Regex("\\bchat gpt\\b"), "chatgpt")
        val target = normalize(name)
        if (target.isEmpty()) return emptyList()
        val labels = titles.map(::normalize)
        val exact = labels.indices.filter { labels[it] == target }
        return exact.ifEmpty { labels.indices.filter { " ${labels[it]} ".contains(" $target ") } }
    }
}
