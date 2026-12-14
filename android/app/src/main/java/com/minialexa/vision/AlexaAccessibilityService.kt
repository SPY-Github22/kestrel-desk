package com.minialexa.vision

import android.accessibilityservice.AccessibilityService
import android.graphics.Bitmap
import android.graphics.Rect
import android.os.Build
import android.os.Bundle
import android.view.Display
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import com.google.android.gms.tasks.Tasks
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.text.TextRecognition
import com.google.mlkit.vision.text.latin.TextRecognizerOptions
import org.json.JSONObject
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

class AlexaAccessibilityService : AccessibilityService() {
    data class Match(val node: AccessibilityNodeInfo, val label: String, val bounds: Rect) {
        fun payload() = JSONObject().put("window", node.windowId).put("package", node.packageName?.toString())
            .put("id", node.viewIdResourceName.orEmpty()).put("label", label).put("bounds", bounds.flattenToString())
    }

    override fun onServiceConnected() { instance = this }
    override fun onInterrupt() {}
    override fun onAccessibilityEvent(event: AccessibilityEvent?) {}
    override fun onDestroy() {
        if (instance === this) instance = null
        super.onDestroy()
    }

    fun visibleNodes(): List<AccessibilityNodeInfo> {
        val root = rootInActiveWindow ?: return emptyList()
        val queue = ArrayDeque<AccessibilityNodeInfo>()
        queue.add(root)
        val visible = mutableListOf<AccessibilityNodeInfo>()
        repeat(550) {
            val node = queue.removeFirstOrNull() ?: return visible
            if (node.isVisibleToUser) {
                visible.add(node)
                for (index in 0 until minOf(node.childCount, 100)) node.getChild(index)?.let(queue::add)
            }
        }
        return visible
    }

    fun exactTarget(query: String, clickable: Boolean): Match? {
        val wanted = query.lowercase().replace(Regex("^(?:where is|find|locate|highlight|click(?: on)?|press|tap)\\s+"), "")
            .replace(Regex("^(?:the|my)\\s+|\\s+(?:button|icon|link)$"), "").trim()
        if (wanted.isEmpty()) return null
        val nodes = visibleNodes()
        val exact = nodes.mapNotNull { node ->
            val label = label(node)
            val target = if (clickable) clickableAncestor(node) else node
            if (target != null && label.equals(wanted, ignoreCase = true)) match(target, label) else null
        }.distinctBy { it.payload().toString() }
        if (exact.size == 1) return exact.single()
        if (clickable) return null

        val tokens = wanted.split(Regex("\\s+")).filter { it.isNotBlank() }
        if (tokens.isEmpty()) return null
        val partial = nodes.mapNotNull { node ->
            val label = label(node)
            val lower = label.lowercase()
            if (label.isNotBlank() && tokens.all { lower.contains(it) }) match(node, label) else null
        }.distinctBy { it.payload().toString() }
        return partial.singleOrNull() ?: partial.firstOrNull { it.node.isClickable }
    }

    fun recheck(target: JSONObject): Match? {
        return visibleNodes().mapNotNull { node ->
            val text = label(node)
            val clickable = clickableAncestor(node) ?: return@mapNotNull null
            match(clickable, text)
        }.distinctBy { it.payload().toString() }.singleOrNull { it.payload().toString() == target.toString() }
    }

    fun type(text: String): Boolean {
        val field = rootInActiveWindow?.findFocus(AccessibilityNodeInfo.FOCUS_INPUT) ?: return false
        if (!field.isEditable || field.isPassword) return false
        val textNow = field.text?.toString().orEmpty()
        val first = field.textSelectionStart.coerceIn(0, textNow.length)
        val last = field.textSelectionEnd.coerceIn(first, textNow.length)
        val next = textNow.replaceRange(first, last, text)
        val args = Bundle().apply { putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, next) }
        return field.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)
    }

    fun scroll(up: Boolean): Boolean {
        val scrollables = visibleNodes().filter { it.isScrollable }
        val node = scrollables.firstOrNull { it.isFocused } ?: scrollables.singleOrNull() ?: return false
        val action = if (up) AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD else AccessibilityNodeInfo.ACTION_SCROLL_FORWARD
        return node.performAction(action)
    }

    /** OCR results may guide the user. They are never executable click targets. */
    fun ocrPoint(query: String): Pair<Int, Int>? {
        if (Build.VERSION.SDK_INT < 30) return null
        val latch = CountDownLatch(1)
        var image: Bitmap? = null
        takeScreenshot(Display.DEFAULT_DISPLAY, mainExecutor, object : TakeScreenshotCallback {
            override fun onSuccess(result: ScreenshotResult) {
                result.hardwareBuffer.use { buffer ->
                    image = Bitmap.wrapHardwareBuffer(buffer, result.colorSpace)?.copy(Bitmap.Config.ARGB_8888, false)
                }
                latch.countDown()
            }
            override fun onFailure(errorCode: Int) { latch.countDown() }
        })
        if (!latch.await(3, TimeUnit.SECONDS)) return null
        val bitmap = image ?: return null
        val recognizer = TextRecognition.getClient(TextRecognizerOptions.DEFAULT_OPTIONS)
        return try {
            val recognized = Tasks.await(recognizer.process(InputImage.fromBitmap(bitmap, 0)), 5, TimeUnit.SECONDS)
            val label = query.replace(Regex("(?i)^(?:where is|find|locate|highlight)\\s+(?:the\\s+)?"), "")
                .replace(Regex("(?i)\\s+(?:button|icon|link)$"), "").trim()
            val lines = recognized.textBlocks.flatMap { it.lines }
            val exact = lines.singleOrNull { it.text.equals(label, ignoreCase = true) }
            val matched = exact ?: lines.singleOrNull { it.text.contains(label, ignoreCase = true) }
            matched?.boundingBox?.let { it.centerX() to it.centerY() }
        } catch (_: Exception) {
            null
        } finally {
            recognizer.close()
            bitmap.recycle()
        }
    }

    companion object {
        @Volatile var instance: AlexaAccessibilityService? = null
            private set

        fun label(node: AccessibilityNodeInfo): String =
            node.contentDescription?.toString()?.takeIf(String::isNotBlank) ?: node.text?.toString().orEmpty()

        fun clickableAncestor(node: AccessibilityNodeInfo): AccessibilityNodeInfo? {
            var candidate: AccessibilityNodeInfo? = node
            repeat(4) {
                val item = candidate ?: return null
                if (item.isClickable && item.isEnabled) return item
                candidate = item.parent
            }
            return null
        }

        fun match(node: AccessibilityNodeInfo, label: String): Match? {
            val bounds = Rect()
            node.getBoundsInScreen(bounds)
            return if (bounds.isEmpty) null else Match(node, label, bounds)
        }
    }
}
