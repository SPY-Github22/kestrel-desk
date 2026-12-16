package com.minialexa.vision

import android.accessibilityservice.AccessibilityService
import android.app.KeyguardManager
import android.graphics.Bitmap
import android.graphics.Rect
import android.os.Build
import android.os.Bundle
import android.os.Looper
import android.view.Display
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo
import com.google.android.gms.tasks.Tasks
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.barcode.BarcodeScanning
import com.google.mlkit.vision.text.TextRecognition
import com.google.mlkit.vision.text.latin.TextRecognizerOptions
import org.json.JSONObject
import org.json.JSONArray
import java.util.concurrent.CompletableFuture
import java.util.concurrent.TimeUnit

class AlexaAccessibilityService : AccessibilityService() {
    data class Match(val node: AccessibilityNodeInfo, val label: String, val bounds: Rect) {
        fun payload() = JSONObject().put("window", node.windowId).put("package", node.packageName?.toString())
            .put("id", node.viewIdResourceName.orEmpty()).put("label", label).put("bounds", bounds.flattenToString())
    }

    private data class AppWindow(val scope: String, val app: String, val title: String)
    private val history = ArrayDeque<AppWindow>()
    override fun onServiceConnected() { instance = this; rememberWindow() }
    override fun onInterrupt() {}
    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event?.eventType == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED ||
            event?.eventType == AccessibilityEvent.TYPE_WINDOWS_CHANGED
        ) rememberWindow()
    }
    override fun onDestroy() {
        if (instance === this) instance = null
        super.onDestroy()
    }

    fun visibleNodes(): List<AccessibilityNodeInfo> {
        val root = rootInActiveWindow ?: return emptyList()
        return visibleNodes(root)
    }

    private fun visibleNodes(root: AccessibilityNodeInfo): List<AccessibilityNodeInfo> {
        val queue = ArrayDeque<AccessibilityNodeInfo>()
        queue.add(root)
        val visible = mutableListOf<AccessibilityNodeInfo>()
        repeat(550) {
            val node = queue.removeFirstOrNull() ?: return visible
            if (node.isVisibleToUser) {
                visible.add(node)
                if (!node.isPassword) {
                    for (index in 0 until minOf(node.childCount, 100)) node.getChild(index)?.let(queue::add)
                }
            }
        }
        return visible
    }

    fun unlocked(): Boolean = !getSystemService(KeyguardManager::class.java).isDeviceLocked

    private fun windowInfo(root: AccessibilityNodeInfo): AppWindow? {
        val pkg = root.packageName?.toString() ?: return null
        val window = root.window ?: return null
        if (window.type != AccessibilityWindowInfo.TYPE_APPLICATION) return null
        val app = runCatching { packageManager.getApplicationLabel(packageManager.getApplicationInfo(pkg, 0)).toString() }
            .getOrDefault(pkg)
        val title = window.title?.toString()?.trim()?.take(160)?.ifBlank { app } ?: app
        return AppWindow("$pkg:${window.id}", app, title)
    }

    private fun rememberWindow() {
        if (!unlocked()) return
        val current = rootInActiveWindow?.let(::windowInfo) ?: return
        synchronized(history) {
            if (history.lastOrNull() == current) return
            if (history.size == 8) history.removeFirst()
            history.addLast(current)
        }
    }

    fun describeHistory(): String? {
        if (!unlocked()) return null
        rememberWindow()
        return synchronized(history) {
            history.getOrNull(history.size - 2)?.let {
                if (it.app == it.title) "Before this, you had ${it.app} open."
                else "Before this, you had ${it.title} open in ${it.app}."
            }
        }
    }

    fun readScreenSnapshot(includeQr: Boolean): JSONObject? {
        if (!unlocked()) return null
        val root = rootInActiveWindow ?: return null
        val current = windowInfo(root) ?: return null
        val nodes = visibleNodes(root)
        val lines = cleanScreenLabels(nodes.filterNot { it.isPassword || it.isEditable }.map(::label)).toMutableList()
        val controls = cleanScreenLabels(nodes.filter { it.isClickable && !it.isPassword && !it.isEditable }.map(::label))
        var qr = emptyList<String>()
        if (Build.VERSION.SDK_INT >= 30 && nodes.none { it.isPassword }) {
            val bounds = Rect().also(root::getBoundsInScreen)
            screenshot(bounds, root.windowId)?.let { bitmap ->
                val recognizer = TextRecognition.getClient(TextRecognizerOptions.DEFAULT_OPTIONS)
                val scanner = if (includeQr) BarcodeScanning.getClient() else null
                try {
                    val image = InputImage.fromBitmap(bitmap, 0)
                    val textTask = recognizer.process(image)
                    val qrTask = scanner?.process(image)
                    val deadline = android.os.SystemClock.elapsedRealtime() + 5_000L
                    runCatching { Tasks.await(textTask, 5, TimeUnit.SECONDS) }.getOrNull()?.let { text ->
                        lines += cleanScreenLabels(text.textBlocks.flatMap { block -> block.lines.map { it.text } })
                    }
                    if (qrTask != null) runCatching {
                        Tasks.await(qrTask, (deadline - android.os.SystemClock.elapsedRealtime()).coerceAtLeast(1), TimeUnit.MILLISECONDS)
                    }.getOrNull()?.let { codes ->
                        qr = codes.mapNotNull { it.rawValue?.takeIf { raw -> raw.length <= 2048 } }.distinct().take(12)
                    }
                } finally {
                    recognizer.close()
                    scanner?.close()
                    // InputImage owns the bitmap reference until ML Kit releases the task.
                }
            }
        }
        val after = rootInActiveWindow?.let(::windowInfo)
        if (after?.scope != current.scope || !unlocked()) return null
        return JSONObject().put("app", current.app).put("title", current.title).put("scope", current.scope)
            .put("lines", JSONArray(cleanScreenLabels(lines))).put("controls", JSONArray(controls)).put("qr", JSONArray(qr))
    }

    private fun screenshot(bounds: Rect? = null, windowId: Int? = null): Bitmap? {
        if (Build.VERSION.SDK_INT < 30 || Looper.myLooper() == Looper.getMainLooper()) return null
        val image = CompletableFuture<Bitmap?>()
        val callback = object : TakeScreenshotCallback {
            override fun onSuccess(result: ScreenshotResult) {
                val bitmap = runCatching {
                    result.hardwareBuffer.use { buffer ->
                        Bitmap.wrapHardwareBuffer(buffer, result.colorSpace)?.copy(Bitmap.Config.ARGB_8888, false)
                    }
                }.getOrNull()
                if (!image.complete(bitmap)) bitmap?.recycle()
            }
            override fun onFailure(errorCode: Int) { image.complete(null) }
        }
        val captureWindow = Build.VERSION.SDK_INT >= 34 && windowId != null
        if (Build.VERSION.SDK_INT >= 34 && windowId != null) {
            takeScreenshotOfWindow(windowId, mainExecutor, callback)
        } else {
            takeScreenshot(Display.DEFAULT_DISPLAY, mainExecutor, callback)
        }
        val bitmap = try { image.get(3, TimeUnit.SECONDS) } catch (_: Exception) { image.cancel(false); null }
        if (bitmap == null || bounds == null || captureWindow) return bitmap
        if (!bounds.intersect(0, 0, bitmap.width, bitmap.height)) {
            bitmap.recycle()
            return null
        }
        return Bitmap.createBitmap(bitmap, bounds.left, bounds.top, bounds.width(), bounds.height()).also {
            if (it !== bitmap) bitmap.recycle()
        }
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

    fun pasteCopied(): Boolean {
        if (!unlocked()) return false
        val root = rootInActiveWindow ?: return false
        val focused = root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
        if (focused?.isPassword == true) return false
        val field = focused?.takeIf { it.isEditable && it.isVisibleToUser && it.isEnabled }
            ?: visibleNodes(root).singleOrNull { it.isEditable && it.isEnabled && !it.isPassword && it.isVisibleToUser }
            ?: return false
        if (!field.isFocused && !field.performAction(AccessibilityNodeInfo.ACTION_FOCUS)) return false
        val current = rootInActiveWindow?.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
        return unlocked() && current != null && current == field && current.isEditable && !current.isPassword &&
            current.performAction(AccessibilityNodeInfo.ACTION_PASTE)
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
        if (!unlocked() || visibleNodes().any { it.isPassword }) return null
        val bitmap = screenshot() ?: return null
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
