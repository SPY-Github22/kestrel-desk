package com.minialexa.vision

import android.net.Uri
import android.os.Bundle
import android.os.SystemClock
import android.view.accessibility.AccessibilityNodeInfo
import org.json.JSONObject

internal class AndroidMeet(private val service: AlexaAccessibilityService) {
    private data class Page(val window: Int, val code: String, val nodes: List<AccessibilityNodeInfo>) {
        fun target() = JSONObject().put("window", window).put("code", code)
    }

    private fun page(): Page? {
        if (!service.unlocked()) return null
        val nodes = service.visibleNodes()
        val address = nodes.singleOrNull {
            it.packageName?.toString() == CHROME && it.viewIdResourceName == "$CHROME:id/url_bar" && !it.isFocused
        } ?: return null
        val text = address.text?.toString()?.trim().orEmpty()
        val uri = Uri.parse(if ("://" in text) text else "https://$text")
        if (uri.scheme != "https" || uri.authority != "meet.google.com") return null
        val code = uri.path.orEmpty().trim('/')
        if (code.isNotEmpty() && !CODE.matches(code)) return null
        return Page(address.windowId, code, nodes.filter { it.windowId == address.windowId })
    }

    private fun matches(page: Page, target: JSONObject): Boolean =
        !target.has("window") || (page.window == target.optInt("window") && page.code == target.optString("code"))

    private fun <T> waitFor(find: () -> T?): T? {
        val deadline = SystemClock.elapsedRealtime() + 6000L
        do {
            find()?.let { return it }
            if (!service.unlocked()) return null
            Thread.sleep(250)
        } while (SystemClock.elapsedRealtime() < deadline)
        return null
    }

    private fun button(page: Page, labels: Set<String>): AccessibilityNodeInfo? {
        return page.nodes.mapNotNull { node ->
            if (!node.isEnabled || node.isPassword || key(node) !in labels) null
            else AlexaAccessibilityService.clickableAncestor(node)?.takeIf { it.windowId == page.window }
        }.distinct().singleOrNull()
    }

    private fun key(node: AccessibilityNodeInfo): String =
        AlexaAccessibilityService.label(node).trim().lowercase().substringBefore(" (").trim()

    private fun input(page: Page): AccessibilityNodeInfo? {
        return page.nodes.filter { it.isEditable && !it.isPassword && it.isEnabled }.singleOrNull {
            key(it) in ENTRY || it.hintText?.toString()?.trim()?.lowercase() in ENTRY
        }
    }

    fun paste(code: String, openLobby: (String) -> Boolean): JSONObject? {
        if (!CODE.matches(code)) return null
        val landing = waitFor { page()?.takeIf { it.code.isEmpty() } } ?: return null
        val target = landing.target()
        if (input(landing) == null) {
            val entry = button(landing, setOf("enter code", "enter a code or link")) ?: return null
            if (!entry.performAction(AccessibilityNodeInfo.ACTION_CLICK)) return null
        }
        val edit = waitFor { page()?.takeIf { matches(it, target) }?.let(::input) } ?: return null
        val args = Bundle().apply { putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, code) }
        if (!edit.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)) return null
        waitFor { page()?.takeIf { matches(it, target) && input(it)?.text?.toString()?.trim() == code } }
            ?: return null
        if (!openLobby("https://meet.google.com/$code")) return null
        return waitFor { page()?.takeIf { it.code == code && it.window == landing.window } }?.target()
    }

    /** The visible action label says what will happen when clicked. */
    private fun media(page: Page, device: String): Pair<Boolean, AccessibilityNodeInfo>? {
        val on = button(page, setOf("turn off $device", "turn off the $device", "mute $device"))
        val off = button(page, setOf("turn on $device", "turn on the $device", "unmute $device"))
        return when {
            on != null && off == null -> true to on
            off != null && on == null -> false to off
            else -> null
        }
    }

    fun turnOff(operation: String, expected: JSONObject): JSONObject? {
        val initial = waitFor { page()?.takeIf { it.code.isNotEmpty() && matches(it, expected) && button(it, JOIN) != null } }
            ?: return null
        val target = initial.target()
        val devices = if (operation == "both_off") listOf("microphone", "camera") else listOf("camera")
        for (device in devices) {
            val state = waitFor { page()?.takeIf { matches(it, target) }?.let { media(it, device) } } ?: return null
            if (state.first) {
                if (!state.second.performAction(AccessibilityNodeInfo.ACTION_CLICK)) return null
                waitFor { page()?.takeIf { matches(it, target) }?.let { media(it, device) }?.takeUnless { it.first } }
                    ?: return null
            }
        }
        return target
    }

    fun preview(expected: JSONObject): JSONObject? = waitFor {
        val current = page()?.takeIf { it.code.isNotEmpty() && matches(it, expected) } ?: return@waitFor null
        if (button(current, JOIN) == null) return@waitFor null
        val mic = media(current, "microphone") ?: return@waitFor null
        val camera = media(current, "camera") ?: return@waitFor null
        current.target().put("mic", mic.first).put("camera", camera.first)
    }

    fun join(target: JSONObject): Boolean {
        val current = page()?.takeIf { target.has("window") && target.has("mic") && target.has("camera") &&
            matches(it, target) && it.code.isNotEmpty() } ?: return false
        if (target.getBoolean("mic") || target.getBoolean("camera") ||
            media(current, "microphone")?.first != false || media(current, "camera")?.first != false) return false
        return button(current, JOIN)?.performAction(AccessibilityNodeInfo.ACTION_CLICK) == true
    }

    companion object {
        private const val CHROME = "com.android.chrome"
        private val CODE = Regex("[a-z]{3}-[a-z]{4}-[a-z]{3}")
        private val ENTRY = setOf("enter a code or link", "enter a meeting code", "enter code", "meeting code")
        private val JOIN = setOf("join now", "ask to join")
    }
}
