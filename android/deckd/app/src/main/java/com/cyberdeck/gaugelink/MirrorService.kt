package com.cyberdeck.gaugelink

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.util.DisplayMetrics
import android.view.WindowManager

/**
 * Mirrors the phone's screen onto the display. MediaProjection draws the screen into an ImageReader and the FramePump keeps the display
 * showing it. On Android 14 and later the system's prompt also offers "A single app": pick that to show just one app.
 *
 * Android requires this to be a foreground service of type mediaProjection that is already in the foreground before it asks for
 * the projection, so startForeground comes first in onStartCommand.
 */
class MirrorService : Service() {

    companion object {
        const val EXTRA_CODE = "code"
        const val EXTRA_DATA = "data"
        const val EXTRA_ROTATE = "rotate"
        const val EXTRA_MODE = "mode"
        const val EXTRA_FPS = "fps"
        const val EXTRA_QUALITY = "quality"
        private const val CHANNEL = "mirror"

        /** The running session's pump, so the phone can read its status and change the scale mode live. */
        @Volatile var pump: FramePump? = null; private set
        val running get() = pump?.running == true
    }

    private var projection: MediaProjection? = null
    private var display: VirtualDisplay? = null
    private var reader: ImageReader? = null
    private var handlerThread: HandlerThread? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent == null || running) return START_NOT_STICKY
        startForegroundNow()
        val code = intent.getIntExtra(EXTRA_CODE, Activity.RESULT_CANCELED)
        @Suppress("DEPRECATION")
        val data: Intent? = if (Build.VERSION.SDK_INT >= 33) intent.getParcelableExtra(EXTRA_DATA, Intent::class.java)
                            else intent.getParcelableExtra(EXTRA_DATA)
        if (data == null) { stopSelf(); return START_NOT_STICKY }
        val rotate = intent.getBooleanExtra(EXTRA_ROTATE, false)
        val mode = runCatching { Frames.ScaleMode.valueOf(intent.getStringExtra(EXTRA_MODE) ?: "") }.getOrDefault(Frames.ScaleMode.FILL)

        val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        val mp = mpm.getMediaProjection(code, data) ?: run { stopSelf(); return START_NOT_STICKY }
        projection = mp
        val ht = HandlerThread("mirror-callbacks").also { it.start() }
        handlerThread = ht
        val handler = Handler(ht.looper)
        // Android 14 refuses createVirtualDisplay until a callback is registered
        mp.registerCallback(object : MediaProjection.Callback() {
            override fun onStop() { stopSelf() }
        }, handler)

        // Capture big enough to COVER the panel in either orientation, so Fill and Stretch stay sharp and Fit loses nothing -
        // the scale mode can then change live without restarting the capture. Never larger than the screen itself.
        val (sw, sh, dpi) = screenSize()
        val s = minOf(maxOf(Frames.W / sw.toFloat(), Frames.H / sh.toFloat(), Frames.H / sw.toFloat(), Frames.W / sh.toFloat()), 1f)
        val cw = ((sw * s).toInt() / 2) * 2
        val ch = ((sh * s).toInt() / 2) * 2
        val ir = ImageReader.newInstance(cw, ch, PixelFormat.RGBA_8888, 2)
        reader = ir
        display = mp.createVirtualDisplay("gaugelink", cw, ch, dpi, DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR, ir.surface, null, handler)

        val p = FramePump("mirror").also { it.mode = mode; it.rotate = rotate }
        pump = p
        p.start(ir, intent.getIntExtra(EXTRA_FPS, 6), intent.getIntExtra(EXTRA_QUALITY, 65), keepPreview = false)
        return START_NOT_STICKY
    }

    @Suppress("DEPRECATION")
    private fun screenSize(): Triple<Int, Int, Int> {
        val wm = getSystemService(Context.WINDOW_SERVICE) as WindowManager
        val dpi = resources.displayMetrics.densityDpi
        return if (Build.VERSION.SDK_INT >= 30) {
            val b = wm.maximumWindowMetrics.bounds
            Triple(b.width(), b.height(), dpi)
        } else {
            val m = DisplayMetrics(); wm.defaultDisplay.getRealMetrics(m)
            Triple(m.widthPixels, m.heightPixels, dpi)
        }
    }

    private fun startForegroundNow() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "Screen mirroring", NotificationManager.IMPORTANCE_LOW))
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val n: Notification = Notification.Builder(this, CHANNEL)
            .setContentTitle("Mirroring to the display")
            .setContentText("Your screen is being sent to the DiaGauge display")
            .setSmallIcon(R.drawable.ic_mirror)
            .setContentIntent(open)
            .setOngoing(true)
            .build()
        if (Build.VERSION.SDK_INT >= 29) startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)
        else startForeground(1, n)
    }

    override fun onDestroy() {
        pump?.stop(); pump = null
        runCatching { display?.release() }
        runCatching { reader?.close() }
        runCatching { projection?.stop() }
        runCatching { handlerThread?.quitSafely() }
        super.onDestroy()
    }
}
