package com.minialexa.ui

import android.content.Context
import android.graphics.BlurMaskFilter
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.RectF
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import kotlin.math.sin

class AlexaOverlay(private val context: Context) {
    private val manager = context.getSystemService(WindowManager::class.java)
    private val handler = Handler(Looper.getMainLooper())
    private var ring: Ring? = null
    private var pointer: Ray? = null
    private val hideRing = Runnable {
        ring?.let { runCatching { manager.removeView(it) } }
        ring = null
    }

    private fun params(width: Int, height: Int, gravity: Int, yOffset: Int = 0) = WindowManager.LayoutParams(
        width, height, WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
            WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
        PixelFormat.TRANSLUCENT,
    ).apply {
        this.gravity = gravity
        this.y = yOffset
        alpha = 0.94f
    }

    fun phase(phase: String, statusText: String = "") {
        handler.removeCallbacks(hideRing)
        if (phase == "IDLE" || !Settings.canDrawOverlays(context)) {
            hideRing.run()
            return
        }
        val color = when (phase) {
            "PROCESSING" -> Color.rgb(151, 115, 255)
            "RESPONDING" -> Color.rgb(30, 240, 172)
            "ERROR" -> Color.rgb(255, 101, 101)
            else -> Color.rgb(42, 205, 250)
        }
        val label = when (phase) {
            "LISTENING" -> "Listening..."
            "PROCESSING" -> "Thinking..."
            "ERROR" -> statusText.ifBlank { "Could not complete that." }
            else -> statusText
        }
        if (ring == null) {
            val dm = context.resources.displayMetrics
            val width = (minOf(dm.widthPixels, (340 * dm.density).toInt())).coerceAtLeast((220 * dm.density).toInt())
            val height = (98 * dm.density).toInt()
            val yOffset = (28 * dm.density).toInt()
            val view = Ring(context)
            if (runCatching { manager.addView(view, params(width, height, Gravity.TOP or Gravity.CENTER_HORIZONTAL, yOffset)) }.isSuccess) {
                ring = view
            }
        }
        ring?.let {
            it.color = color
            it.statusText = label
            it.invalidate()
        }
        if (phase in setOf("RESPONDING", "ERROR")) handler.postDelayed(hideRing, 2800)
    }

    fun point(x: Int, y: Int, label: String): Boolean {
        if (!Settings.canDrawOverlays(context)) return false
        handler.post {
            pointer?.let { runCatching { manager.removeView(it) } }
            val view = Ray(context, x.toFloat(), y.toFloat(), label)
            if (runCatching { manager.addView(view, params(-1, -1, Gravity.TOP or Gravity.START)) }.isSuccess) {
                pointer = view
                handler.postDelayed({
                    if (pointer === view) {
                        runCatching { manager.removeView(view) }
                        pointer = null
                    }
                }, 2600)
            }
        }
        return true
    }

    private class Ring(context: Context) : View(context) {
        private val dp = context.resources.displayMetrics.density
        private val ringPaint = Paint(Paint.ANTI_ALIAS_FLAG)
        private val glowPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            maskFilter = BlurMaskFilter(8f * dp, BlurMaskFilter.Blur.NORMAL)
        }
        private val pillPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.argb(220, 14, 22, 32)
            style = Paint.Style.FILL
        }
        private val borderPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            style = Paint.Style.STROKE
            strokeWidth = 1.5f * dp
        }
        private val textPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.rgb(228, 242, 250)
            textSize = 13f * dp
            textAlign = Paint.Align.CENTER
        }
        var color = Color.CYAN
        var statusText = ""

        override fun onDraw(canvas: Canvas) {
            val cx = width / 2f
            val cy = 26f * dp
            val pulse = sin(SystemClock.uptimeMillis() / 220.0).toFloat()
            val r = (17f + pulse * 1.8f) * dp
            glowPaint.color = color
            glowPaint.style = Paint.Style.STROKE
            glowPaint.strokeWidth = 5f * dp
            canvas.drawCircle(cx, cy, r, glowPaint)

            ringPaint.color = color
            ringPaint.style = Paint.Style.STROKE
            ringPaint.strokeWidth = 3.2f * dp
            canvas.drawCircle(cx, cy, r, ringPaint)

            if (statusText.isNotBlank()) {
                val clipped = if (statusText.length > 52) statusText.take(49) + "..." else statusText
                val textW = textPaint.measureText(clipped)
                val pillW = (textW + 28f * dp).coerceIn(90f * dp, width - 16f * dp)
                val top = 54f * dp
                val bottom = top + 32f * dp
                val rect = RectF(cx - pillW / 2f, top, cx + pillW / 2f, bottom)
                canvas.drawRoundRect(rect, 16f * dp, 16f * dp, pillPaint)
                borderPaint.color = color
                canvas.drawRoundRect(rect, 16f * dp, 16f * dp, borderPaint)
                canvas.drawText(clipped, cx, top + 21f * dp, textPaint)
            }
            postInvalidateOnAnimation()
        }
    }

    private class Ray(context: Context, private val x: Float, private val y: Float, private val label: String) : View(context) {
        private val dp = context.resources.displayMetrics.density
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        private val glowPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.rgb(42, 205, 250)
            style = Paint.Style.STROKE
            strokeWidth = 6f * dp
            maskFilter = BlurMaskFilter(7f * dp, BlurMaskFilter.Blur.NORMAL)
        }
        private val pillPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.argb(230, 12, 20, 30)
            style = Paint.Style.FILL
        }
        private val textPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.rgb(228, 246, 255)
            textSize = 13f * dp
        }
        private val start = SystemClock.uptimeMillis()

        override fun onDraw(canvas: Canvas) {
            val elapsed = SystemClock.uptimeMillis() - start
            val progress = (elapsed / 320f).coerceIn(0f, 1f)
            val startY = 54f * dp
            val px = width / 2f + (x - width / 2f) * progress
            val py = startY + (y - startY) * progress
            canvas.drawLine(width / 2f, startY, px, py, glowPaint)

            paint.color = Color.rgb(125, 224, 244)
            paint.strokeWidth = 2.8f * dp
            paint.style = Paint.Style.STROKE
            canvas.drawLine(width / 2f, startY, px, py, paint)
            if (progress == 1f) {
                val radius = (15f + 3f * sin(elapsed / 90.0).toFloat()) * dp
                canvas.drawCircle(px, py, radius, glowPaint)
                canvas.drawCircle(px, py, radius, paint)
                val clean = label.take(36)
                if (clean.isNotBlank()) {
                    val boxW = (textPaint.measureText(clean) + 22f * dp).coerceAtMost(width - 24f * dp)
                    val boxH = 30f * dp
                    val left = (px - boxW / 2f).coerceIn(12f * dp, (width - boxW - 12f * dp).coerceAtLeast(12f * dp))
                    val top = if (py + radius + boxH + 16f * dp < height) py + radius + 8f * dp else (py - radius - boxH - 8f * dp).coerceAtLeast(12f * dp)
                    val rect = RectF(left, top, left + boxW, top + boxH)
                    canvas.drawRoundRect(rect, 10f * dp, 10f * dp, pillPaint)
                    paint.strokeWidth = 1.5f * dp
                    canvas.drawRoundRect(rect, 10f * dp, 10f * dp, paint)
                    canvas.drawText(clean, left + 11f * dp, top + 20f * dp, textPaint)
                }
            }
            postInvalidateOnAnimation()
        }
    }
}
