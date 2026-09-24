package com.cyberdeck.gaugelink

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Matrix
import android.graphics.Paint
import android.graphics.RectF
import android.graphics.Typeface
import android.text.Layout
import android.text.StaticLayout
import android.text.TextPaint
import java.io.ByteArrayOutputStream
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * Everything the display is sent is an 800x480 JPEG: its panel resolution, and both sides are multiples of 16, which the
 * hardware JPEG decoder needs. Bitmap.compress gives baseline 4:2:0 JPEG, which is exactly what that decoder handles best.
 */
object Frames {
    const val W = 800
    const val H = 480

    /** How a picture of a different shape is put on the 5:3 panel. */
    enum class ScaleMode(val label: String) {
        FILL("Fill"),          // covers the whole panel, crops what overflows - no black bars
        FIT("Fit"),            // everything visible, black bars where the shapes differ
        STRETCH("Stretch");    // covers the panel by distorting the picture
    }

    private val filter = Paint(Paint.FILTER_BITMAP_FLAG or Paint.ANTI_ALIAS_FLAG)

    /** Puts `src` on the panel. `rotate` turns a portrait source sideways first so it suits the landscape panel. */
    fun compose(src: Bitmap, rotate: Boolean = false, mode: ScaleMode = ScaleMode.FILL, reuse: Bitmap? = null): Bitmap {
        val out = if (reuse != null && reuse.width == W && reuse.height == H) reuse else Bitmap.createBitmap(W, H, Bitmap.Config.ARGB_8888)
        val c = Canvas(out)
        c.drawColor(Color.BLACK)
        val sw = if (rotate) src.height else src.width
        val sh = if (rotate) src.width else src.height
        val fx = W / sw.toFloat()
        val fy = H / sh.toFloat()
        val (sx, sy) = when (mode) {
            ScaleMode.FILL -> maxOf(fx, fy).let { it to it }
            ScaleMode.FIT -> minOf(fx, fy).let { it to it }
            ScaleMode.STRETCH -> fx to fy
        }
        val m = Matrix()
        if (rotate) { m.postRotate(90f); m.postTranslate(src.height.toFloat(), 0f) }
        m.postScale(sx, sy)
        m.postTranslate((W - sw * sx) / 2f, (H - sh * sy) / 2f)
        c.drawBitmap(src, m, filter)
        return out
    }

    fun jpeg(bmp: Bitmap, quality: Int = 70): ByteArray {
        val o = ByteArrayOutputStream(64 * 1024)
        bmp.compress(Bitmap.CompressFormat.JPEG, quality.coerceIn(30, 95), o)
        return o.toByteArray()
    }

    /** A readable text card: a title bar, then the text wrapped and sized to fit the panel. */
    fun textCard(text: String, title: String = "From my phone"): Bitmap {
        val bmp = Bitmap.createBitmap(W, H, Bitmap.Config.ARGB_8888)
        val c = Canvas(bmp)
        c.drawColor(Color.parseColor("#0A0E14"))
        val panel = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.parseColor("#151C26") }
        c.drawRoundRect(RectF(16f, 16f, W - 16f, H - 16f), 18f, 18f, panel)
        val accent = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.parseColor("#3CC8BE") }
        c.drawRoundRect(RectF(16f, 16f, W - 16f, 70f), 18f, 18f, accent)
        c.drawRect(16f, 50f, W - 16f, 70f, accent)

        val head = TextPaint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.parseColor("#04201E"); textSize = 26f; typeface = Typeface.DEFAULT_BOLD
        }
        c.drawText(title, 36f, 53f, head)
        val stamp = SimpleDateFormat("HH:mm", Locale.getDefault()).format(Date())
        c.drawText(stamp, W - 36f - head.measureText(stamp), 53f, head)

        // largest size that still fits the body area
        val body = TextPaint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.parseColor("#E8EEF4"); typeface = Typeface.DEFAULT }
        val boxW = W - 72; val boxH = H - 70 - 56
        var size = 64f
        var layout: StaticLayout
        while (true) {
            body.textSize = size
            layout = StaticLayout.Builder.obtain(text, 0, text.length, body, boxW)
                .setAlignment(Layout.Alignment.ALIGN_NORMAL).setLineSpacing(0f, 1.1f).build()
            if (layout.height <= boxH || size <= 18f) break
            size -= 3f
        }
        c.save()
        c.translate(36f, 70f + 28f + maxOf(0, (boxH - layout.height) / 2).toFloat())
        layout.draw(c)
        c.restore()
        return bmp
    }
}
