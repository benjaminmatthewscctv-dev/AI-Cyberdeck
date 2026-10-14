package com.cyberdeck.gaugelink

import android.graphics.Bitmap
import android.media.ImageReader

/**
 * Takes whatever is drawn into an ImageReader - the mirrored phone screen, or the second screen's own content - and keeps the display
 * showing it. Shared by both modes so the rules the hardware taught us live in one place:
 *
 *  - one frame in flight, and never more than 8 a second: past that the display's decoder stops acknowledging and it wedges until it
 *    is power-cycled, since it has no reset line;
 *  - when it does stop answering, back off rather than hammer it, and say plainly that it needs a power cycle;
 *  - nothing is sent while the picture is unchanged - the ImageReader only produces an image when something was drawn, and the
 *    display simply keeps showing the last frame.
 *
 * `mode` and `rotate` are read every frame, so the phone can change them while it runs.
 *
 * In the car the display has a drive lock: above walking speed it drops pictures and shows its gauges. The pump asks the display
 * (`Cv`, about once a second, when its firmware has vehicle support) and sends nothing while the lock holds, so a moving car is not
 * streaming video to a screen that is not showing it - and the phone can say why the picture stopped.
 */
class FramePump(private val threadName: String) {
    companion object { const val PAUSED = "Paused while the vehicle is moving" }

    @Volatile var status = ""; private set
    @Volatile var fps = 0f; private set
    @Volatile var lastFrameMs = 0L; private set
    @Volatile var lastFrameBytes = 0; private set
    /** The last frame exactly as the display shows it - the phone draws it as a live, touchable preview. */
    @Volatile var preview: Bitmap? = null; private set
    @Volatile var running = false; private set

    @Volatile var mode = Frames.ScaleMode.FILL
    @Volatile var rotate = false

    private var thread: Thread? = null

    fun start(reader: ImageReader, targetFps: Int, quality: Int, keepPreview: Boolean) {
        if (running) return
        running = true
        status = "starting"
        thread = Thread({ loop(reader, targetFps.coerceIn(1, GaugeLink.MAX_FPS), quality, keepPreview) }, threadName).also { it.start() }
    }

    fun stop() {
        running = false
        runCatching { thread?.join(1500) }
        thread = null
        fps = 0f
    }

    private fun loop(ir: ImageReader, targetFps: Int, quality: Int, keepPreview: Boolean) {
        val period = 1000L / targetFps
        var tight: ByteArray? = null
        var shot: Bitmap? = null
        var frame: Bitmap? = null
        var fails = 0
        var paused = false
        var lastJpg: ByteArray? = null
        val stamps = ArrayDeque<Long>()
        while (running) {
            val t0 = System.currentTimeMillis()
            if (Vehicle.supported == true && t0 - Vehicle.lastPoll > 1000) runCatching { Vehicle.poll() }
            if (Vehicle.lock) {
                status = PAUSED; fps = 0f; paused = true
                runCatching { ir.acquireLatestImage()?.close() }          // keep the capture flowing; nothing is sent
                Thread.sleep(250); continue
            }
            if (paused) {
                // the display went to its gauges while locked, and a still picture produces no new image: put the last one back
                paused = false
                lastJpg?.let { runCatching { Display.sendFrame(it) } }
                status = "live"
            }
            val img = try { ir.acquireLatestImage() } catch (e: Exception) { null }
            if (img == null) { Thread.sleep(15); continue }
            val result: GaugeLink.FrameResult
            val size: Int
            try {
                try {
                    // Row by row: rows are often padded wider than the image, and on many phones the last row's padding is missing
                    // from the buffer, so a straight copyPixelsFromBuffer of the padded size throws.
                    val plane = img.planes[0]
                    val w = img.width; val h = img.height; val rowBytes = w * plane.pixelStride
                    if (tight == null || tight.size != rowBytes * h) tight = ByteArray(rowBytes * h)
                    val buf = plane.buffer
                    for (y in 0 until h) { buf.position(y * plane.rowStride); buf.get(tight, y * rowBytes, rowBytes) }
                    if (shot == null || shot.width != w || shot.height != h) shot = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
                    shot!!.copyPixelsFromBuffer(java.nio.ByteBuffer.wrap(tight))
                } finally { img.close() }
                frame = Frames.compose(shot!!, rotate, mode, frame)
                if (keepPreview) preview = frame!!.copy(Bitmap.Config.ARGB_8888, false)
                val jpg = Frames.jpeg(frame!!, quality)
                size = jpg.size
                lastJpg = jpg
                result = Display.sendFrame(jpg)            // this phone's USB, deckhub's gauge, or the gauge link over WiFi
            } catch (e: Exception) {
                status = "capture error: ${e.message?.take(60)}"     // one bad frame must not end the session
                Thread.sleep(200); continue
            }
            if (result.ok) {
                fails = 0; lastFrameMs = result.millis; lastFrameBytes = size; status = "live"
                stamps.addLast(System.currentTimeMillis()); while (stamps.size > 12) stamps.removeFirst()
                if (stamps.size > 1) fps = (stamps.size - 1) * 1000f / (stamps.last() - stamps.first()).coerceAtLeast(1)
            } else {
                fails++
                status = when {
                    !Display.isOpen -> "display disconnected"
                    fails >= 4 -> "display not responding - power-cycle it (unplug for a few seconds)"
                    else -> "frame failed: ${result.error}"
                }
                Thread.sleep(if (fails >= 4) 3000 else 300)
                continue
            }
            val wait = period - (System.currentTimeMillis() - t0)
            if (wait > 0) Thread.sleep(wait)
        }
    }
}
