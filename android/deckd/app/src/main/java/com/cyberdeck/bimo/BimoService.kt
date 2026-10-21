package com.cyberdeck.bimo

import android.app.Activity
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.AudioManager
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.util.Log
import org.json.JSONObject
import java.io.BufferedOutputStream
import java.io.ByteArrayOutputStream
import java.io.DataInputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.concurrent.thread

/**
 * The phone's link to the BIMO display, Android-Auto style: screen mirror (projection -> JPEG -> BMR1 on 5833), media audio
 * (BimoAudio -> 5835) and sensors + GPS (BimoHub -> 5834). Each part follows its switch; the target (display direct, or via the
 * cyberdeck Pi) and the audio route (auto with the 3.5 mm jack, display, phone) can be changed while it runs - from this phone
 * or from the display's hub controls - and the links restart on the new host.
 *
 * Android requires the media-projection foreground service to be up before the projection is used, so startForeground is first.
 */
class BimoService : Service() {
    companion object {
        const val TAG = "BimoLink"
        const val EXTRA_CODE = "code"; const val EXTRA_DATA = "data"
        const val ACTION_STOP = "com.cyberdeck.bimo.STOP"; const val ACTION_APPLY = "com.cyberdeck.bimo.APPLY"
        private const val CH = "bimo-link"; private const val NOTE_ID = 7201
        @Volatile var instance: BimoService? = null
        /** the projection token survives the service for a re-start without a new prompt (same process) */
        @Volatile private var lastCode = 0; @Volatile private var lastData: Intent? = null
        fun hasProjection() = lastData != null
        fun stop(ctx: Context) = ctx.startService(Intent(ctx, BimoService::class.java).setAction(ACTION_STOP))
        fun apply(ctx: Context) { if (instance != null) ctx.startService(Intent(ctx, BimoService::class.java).setAction(ACTION_APPLY)) }
    }

    private var projection: MediaProjection? = null
    private var vdisplay: VirtualDisplay? = null
    private var reader: ImageReader? = null
    private var handlerThread: HandlerThread? = null
    private var mirrorSocket: Socket? = null
    private val mirrorStop = AtomicBoolean(true)
    private var audio: BimoAudio? = null
    private var hub: BimoHub? = null
    @Volatile private var latest: ByteArray? = null
    private val frameLock = Object()
    private var screenW = 0; private var screenH = 0
    private var host = ""
    private val lock = Any()

    private val headset = object : BroadcastReceiver() {
        override fun onReceive(c: Context, i: Intent) {
            if (i.action == AudioManager.ACTION_HEADSET_PLUG) {
                BimoLink.headsetPlugged = i.getIntExtra("state", 0) == 1
                BimoLink.changed()
                thread { applyAll("jack " + if (BimoLink.headsetPlugged) "in" else "out") }
            }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> { stopSelf(); return START_NOT_STICKY }
            ACTION_APPLY -> { thread { applyAll("settings changed") }; return START_STICKY }
        }
        if (intent == null) return START_NOT_STICKY
        startForegroundNow()
        val code = intent.getIntExtra(EXTRA_CODE, Activity.RESULT_CANCELED)
        @Suppress("DEPRECATION")
        val data: Intent? = if (Build.VERSION.SDK_INT >= 33) intent.getParcelableExtra(EXTRA_DATA, Intent::class.java) else intent.getParcelableExtra(EXTRA_DATA)
        if (data != null) { lastCode = code; lastData = data }
        instance = this; BimoLink.running = true
        BimoLink.refreshHeadset(this)
        registerReceiver(headset, IntentFilter(AudioManager.ACTION_HEADSET_PLUG))
        thread(name = "bimo-start") { applyAll("start") }
        return START_STICKY
    }

    /** (Re)start every link according to the switches, the target and the audio route. */
    private fun applyAll(why: String) = synchronized(lock) {
        val wantHost = BimoLink.hostFor(this)
        var h = wantHost
        if (h.isBlank() && BimoLink.target(this) == "display") {
            setStatus("looking for the display's beacon..."); h = BimoLink.discover() ?: ""
            if (h.isBlank()) { setStatus("display not found: join its wifi or type its address"); return }
            BimoLink.setDisplayHost(this, h)
        }
        if (h != host) { stopLinks(); host = h; BimoLink.resolvedHost = h }
        Log.i(TAG, "apply ($why): host=$host mirror=${BimoLink.want(this, "mirror")} audio=${BimoLink.audioToDisplay(this) && BimoLink.want(this, "audio")} sensors=${BimoLink.want(this, "sensors")}")
        if (projection == null && lastData != null && (BimoLink.want(this, "mirror") || BimoLink.want(this, "audio"))) {
            val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
            projection = runCatching { mpm.getMediaProjection(lastCode, lastData!!) }.getOrNull()
            projection?.registerCallback(object : MediaProjection.Callback() { override fun onStop() { projection = null; lastData = null; stopMirror(); audio?.stop(); audio = null; setStatus("capture ended") } }, null)
        }
        // mirror
        if (BimoLink.want(this, "mirror") && projection != null) { if (mirrorStop.get()) startMirror() }
        else stopMirror()
        // audio: the switch, and the route (3.5 mm jack = the phone plays into the car itself)
        val audioOn = BimoLink.want(this, "audio") && BimoLink.audioToDisplay(this) && projection != null
        if (audioOn && audio == null) audio = BimoAudio(projection!!, host) { BimoLink.audioStatus = it; BimoLink.changed() }.also { it.start() }
        if (!audioOn && audio != null) { audio?.stop(); audio = null; BimoLink.audioStatus = if (BimoLink.headsetPlugged) "3.5 mm jack: the phone plays into the car" else "off"; BimoLink.changed() }
        // sensors + the display's controls
        if (BimoLink.want(this, "sensors") && hub == null) hub = BimoHub(this, host, { BimoLink.hubStatus = it; BimoLink.changed() }, ::onDisplayControl).also { it.start() }
        if (!BimoLink.want(this, "sensors") && hub != null) { hub?.stop(); hub = null; BimoLink.hubStatus = "off"; BimoLink.changed() }
        hub?.let { it.state("route", if (BimoLink.target(this) == "deck") 1 else 0); it.state("audio", if (audioOn) 1 else 0); it.state("mirror", if (!mirrorStop.get()) 1 else 0) }
        setStatus("linked to $host" + (if (BimoLink.target(this) == "deck") " (via the deck)" else ""))
        if (!BimoLink.want(this, "mirror") && !BimoLink.want(this, "audio") && !BimoLink.want(this, "sensors")) { setStatus("nothing selected"); stopSelf() }
    }

    /** A control flipped on the display (its DECK / BIMO panel): route, audio, mirror. */
    private fun onDisplayControl(id: String, v: Int) {
        when (id) {
            "route" -> BimoLink.setTarget(this, if (v != 0) "deck" else "display")
            "audio" -> BimoLink.setAudioRoute(this, if (v != 0) "display" else "phone")
            "mirror" -> BimoLink.setWant(this, "mirror", v != 0)
            else -> return
        }
        thread { applyAll("display ctrl $id=$v") }
    }

    fun displayAudioOut(mode: Int): Boolean { val h = hub ?: return false; h.audioOut(mode); return true }

    private fun stopLinks() { stopMirror(); audio?.stop(); audio = null; hub?.stop(); hub = null }

    // ---------------- mirror ----------------
    private fun startMirror() {
        val dm = resources.displayMetrics
        screenW = dm.widthPixels; screenH = dm.heightPixels
        val targetW = BimoLink.width(this); val quality = BimoLink.quality(this)
        val scale = if (screenW > targetW) targetW.toDouble() / screenW else 1.0
        val w = (screenW * scale).toInt() and 0x7ffe; val h = (screenH * scale).toInt() and 0x7ffe
        handlerThread = HandlerThread("bimo-capture").also { it.start() }
        val handler = Handler(handlerThread!!.looper)
        reader = ImageReader.newInstance(w, h, PixelFormat.RGBA_8888, 2)
        reader!!.setOnImageAvailableListener({ r ->
            val img = r.acquireLatestImage() ?: return@setOnImageAvailableListener
            try {
                val plane = img.planes[0]; val stride = plane.rowStride / plane.pixelStride
                val bmp = Bitmap.createBitmap(stride, img.height, Bitmap.Config.ARGB_8888); bmp.copyPixelsFromBuffer(plane.buffer)
                val cropped = if (stride != img.width) Bitmap.createBitmap(bmp, 0, 0, img.width, img.height) else bmp
                val bos = ByteArrayOutputStream(256 * 1024); cropped.compress(Bitmap.CompressFormat.JPEG, quality, bos)
                synchronized(frameLock) { latest = bos.toByteArray(); frameLock.notifyAll() }
            } catch (e: Exception) { Log.w(TAG, "frame: $e") } finally { img.close() }
        }, handler)
        vdisplay = projection!!.createVirtualDisplay("bimo", w, h, dm.densityDpi, DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR, reader!!.surface, null, handler)
        mirrorStop.set(false)
        BimoLink.mirrorStatus = "capturing ${w}x${h}"; BimoLink.changed()
        thread(name = "bimo-mirror") { mirrorLoop(host, BimoLink.fps(this)) }
    }

    private fun stopMirror() {
        if (mirrorStop.getAndSet(true)) return
        synchronized(frameLock) { frameLock.notifyAll() }
        try { mirrorSocket?.close() } catch (_: Exception) {}
        vdisplay?.release(); vdisplay = null; reader?.close(); reader = null; handlerThread?.quitSafely(); handlerThread = null
        BimoLink.mirrorStatus = "off"; BimoLink.changed()
    }

    private fun mirrorLoop(host: String, maxFps: Int) {
        while (!mirrorStop.get()) {
            try {
                val s = Socket(); s.tcpNoDelay = true; s.connect(InetSocketAddress(host, BimoProto.PORT_MIRROR), 5000); mirrorSocket = s
                val out = BufferedOutputStream(s.getOutputStream(), 256 * 1024); val inp = DataInputStream(s.getInputStream())
                val hello = JSONObject().put("name", Build.MODEL).put("role", "phone").put("w", screenW).put("h", screenH).put("touch", BimoTouchService.instance != null)
                BimoProto.write(out, BimoProto.T_HELLO, hello.toString().toByteArray()); out.flush()
                BimoLink.mirrorStatus = "mirroring to $host"; BimoLink.changed()
                thread(name = "bimo-rx") {
                    try {
                        while (!mirrorStop.get()) {
                            val (t, p) = BimoProto.read(inp) ?: break
                            when (t) {
                                BimoProto.T_TOUCH -> { val j = JSONObject(String(p)); BimoTouchService.instance?.touch(j.getDouble("x"), j.getDouble("y"), j.getInt("s")) }
                                BimoProto.T_KEY -> { val j = JSONObject(String(p)); BimoTouchService.instance?.key(j.getString("k")) }
                                BimoProto.T_BYE -> { BimoLink.setWant(this, "mirror", false); BimoLink.mirrorStatus = "ended by the display"; thread { applyAll("bye") } }
                            }
                        }
                    } catch (e: Exception) { Log.i(TAG, "rx end: $e") }
                    try { s.close() } catch (_: Exception) {}
                }
                val minInterval = 1000L / maxFps.coerceIn(1, 30)
                var lastSent = 0L; var sentSeq: ByteArray? = null; var lastPing = System.currentTimeMillis()
                while (!mirrorStop.get() && !s.isClosed) {
                    val f: ByteArray? = synchronized(frameLock) { if (latest === sentSeq) frameLock.wait(200); latest }
                    val now = System.currentTimeMillis()
                    if (f != null && f !== sentSeq && now - lastSent >= minInterval) { BimoProto.write(out, BimoProto.T_JPEG, f); out.flush(); sentSeq = f; lastSent = now }
                    if (now - lastPing > 5000) { BimoProto.write(out, BimoProto.T_PING, ByteArray(0)); out.flush(); lastPing = now }
                }
            } catch (e: Exception) {
                if (!mirrorStop.get()) { BimoLink.mirrorStatus = "mirror link: ${e.message}"; BimoLink.changed(); try { Thread.sleep(2000) } catch (_: InterruptedException) {} }
            } finally { try { mirrorSocket?.close() } catch (_: Exception) {} }
        }
    }

    // ---------------- housekeeping ----------------
    private fun setStatus(s: String) { BimoLink.status = s; BimoLink.changed(); Log.i(TAG, s)
        runCatching { getSystemService(NotificationManager::class.java).notify(NOTE_ID, note(s)) } }

    private fun note(text: String): Notification = Notification.Builder(this, CH)
        .setContentTitle("BIMO display").setContentText(text).setSmallIcon(android.R.drawable.ic_menu_view).setOngoing(true)
        .setContentIntent(PendingIntent.getActivity(this, 0, Intent(this, BimoActivity::class.java), PendingIntent.FLAG_IMMUTABLE))
        .addAction(Notification.Action.Builder(null, "Stop", PendingIntent.getService(this, 1, Intent(this, BimoService::class.java).setAction(ACTION_STOP), PendingIntent.FLAG_IMMUTABLE)).build())
        .build()

    private fun startForegroundNow() {
        getSystemService(NotificationManager::class.java).createNotificationChannel(NotificationChannel(CH, "BIMO display", NotificationManager.IMPORTANCE_LOW))
        val n = note("starting")
        if (Build.VERSION.SDK_INT >= 29) startForeground(NOTE_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION or ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION)
        else startForeground(NOTE_ID, n)
    }

    override fun onDestroy() {
        runCatching { unregisterReceiver(headset) }
        synchronized(lock) { stopLinks(); projection?.stop(); projection = null }
        instance = null; BimoLink.running = false
        BimoLink.status = "stopped"; BimoLink.mirrorStatus = ""; BimoLink.audioStatus = ""; BimoLink.hubStatus = ""; BimoLink.changed()
        super.onDestroy()
    }
}
