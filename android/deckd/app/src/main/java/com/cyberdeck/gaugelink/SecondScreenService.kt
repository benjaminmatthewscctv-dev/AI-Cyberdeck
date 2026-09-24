package com.cyberdeck.gaugelink

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Presentation
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.SystemClock
import android.view.Display
import android.view.InputDevice
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.ViewGroup
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import org.json.JSONObject

/**
 * The display as a second screen: its own 800x480 screen that this app draws into, so the phone stays free for anything else.
 *
 * A private virtual display is created at exactly the panel's size, a Presentation puts a web browser on it, and the FramePump sends
 * whatever it draws. Nothing is scaled, so it always fills the panel exactly.
 *
 * Why a browser and not "any app": Android does not let an ordinary app launch other apps onto a screen it created - an app could
 * otherwise read another app's content off its own surface. A browser covers most of what you would put on a second screen
 * (video, dashboards, documents, the deck's own web UI), and it is ours to drive.
 *
 * The display has no working touch, so the phone drives it: the app shows the live picture and taps and drags on it are replayed here.
 * Runs as a foreground service of type connectedDevice - it is driving a USB display.
 */
class SecondScreenService : Service() {

    companion object {
        const val EXTRA_URL = "url"
        const val EXTRA_DPI = "dpi"
        private const val CHANNEL = "second"
        const val CLOCK_URL = "gaugelink:clock"

        @Volatile var instance: SecondScreenService? = null; private set
        val running get() = instance != null
    }

    val pump = FramePump("second-screen")
    @Volatile var title = ""; private set
    @Volatile var url = ""; private set
    @Volatile var error: String? = null; private set

    private val main = Handler(Looper.getMainLooper())
    private var display: VirtualDisplay? = null
    private var reader: ImageReader? = null
    private var screen: Screen? = null
    private var downTime = 0L

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (instance != null) { intent?.getStringExtra(EXTRA_URL)?.let { load(it) }; return START_NOT_STICKY }
        startForegroundNow()
        instance = this
        val dpi = intent?.getIntExtra(EXTRA_DPI, 160) ?: 160
        val ir = ImageReader.newInstance(Frames.W, Frames.H, PixelFormat.RGBA_8888, 2)
        reader = ir
        val dm = getSystemService(Context.DISPLAY_SERVICE) as DisplayManager
        // OWN_CONTENT_ONLY: a private screen of our own, not a mirror of the phone's
        val vd = dm.createVirtualDisplay("gaugelink-second", Frames.W, Frames.H, dpi, ir.surface,
                                         DisplayManager.VIRTUAL_DISPLAY_FLAG_OWN_CONTENT_ONLY)
        display = vd
        try {
            screen = Screen(this, vd.display).also { it.show() }
        } catch (e: Exception) {
            error = "could not open the second screen: ${e.message}"
        }
        pump.mode = Frames.ScaleMode.FIT          // already exactly 800x480: nothing to scale
        pump.start(ir, GaugeLink.MAX_FPS, 72, keepPreview = true)
        load(intent?.getStringExtra(EXTRA_URL) ?: CLOCK_URL)
        return START_NOT_STICKY
    }

    // ---------------------------------------------------------------- driven from the phone

    fun load(target: String) = main.post {
        val web = screen?.web ?: return@post
        if (target == CLOCK_URL) { web.loadDataWithBaseURL("https://gaugelink.local/", CLOCK_PAGE, "text/html", "utf-8", null); url = CLOCK_URL; return@post }
        val u = target.trim().let { if (it.contains("://") || it.startsWith("about:")) it else if (it.contains(".") && !it.contains(" ")) "https://$it" else "https://www.google.com/search?q=" + android.net.Uri.encode(it) }
        url = u
        web.loadUrl(u)
    }

    fun back() = main.post { screen?.web?.let { if (it.canGoBack()) it.goBack() } }
    fun forward() = main.post { screen?.web?.let { if (it.canGoForward()) it.goForward() } }
    fun reload() = main.post { screen?.web?.reload() }
    fun zoom(percent: Int) = main.post { screen?.web?.settings?.textZoom = percent }
    fun scroll(dy: Int) = main.post { screen?.web?.scrollBy(0, dy) }

    /** A touch at display coordinates (0..800, 0..480), replayed as if the panel itself had been touched. */
    fun touch(action: Int, x: Float, y: Float) = main.post {
        val root = screen?.root ?: return@post
        val now = SystemClock.uptimeMillis()
        if (action == MotionEvent.ACTION_DOWN) downTime = now
        val ev = MotionEvent.obtain(downTime, now, action, x, y, 0)
        ev.source = InputDevice.SOURCE_TOUCHSCREEN
        root.dispatchTouchEvent(ev)
        ev.recycle()
    }

    /** Types into whatever field has focus on the second screen. */
    fun type(text: String) = main.post {
        screen?.web?.evaluateJavascript("document.execCommand('insertText', false, ${JSONObject.quote(text)})", null)
    }

    fun key(code: Int) = main.post {
        val web = screen?.web ?: return@post
        val now = SystemClock.uptimeMillis()
        web.dispatchKeyEvent(KeyEvent(now, now, KeyEvent.ACTION_DOWN, code, 0))
        web.dispatchKeyEvent(KeyEvent(now, now, KeyEvent.ACTION_UP, code, 0))
    }

    // ---------------------------------------------------------------- the screen itself

    private inner class Screen(ctx: Context, d: Display) : Presentation(ctx, d) {
        lateinit var root: FrameLayout
        lateinit var web: WebView

        @SuppressLint("SetJavaScriptEnabled")
        override fun onCreate(savedInstanceState: Bundle?) {
            super.onCreate(savedInstanceState)
            root = FrameLayout(context).apply { setBackgroundColor(Color.BLACK) }
            web = WebView(context).apply {
                settings.javaScriptEnabled = true
                settings.domStorageEnabled = true
                settings.mediaPlaybackRequiresUserGesture = false
                settings.useWideViewPort = true
                settings.loadWithOverviewMode = true
                settings.textZoom = 110
                webChromeClient = WebChromeClient()
                webViewClient = object : WebViewClient() {
                    // links to apps (youtube://, intent://) cannot open on a screen we own; keep ordinary web links here
                    override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                        val scheme = request.url.scheme ?: return true
                        return scheme != "http" && scheme != "https"
                    }
                    override fun onPageFinished(view: WebView, u: String) {
                        // inside WebView.apply, bare `title`/`url` would be the WebView's own read-only properties
                        this@SecondScreenService.title = view.title ?: ""
                        if (this@SecondScreenService.url != CLOCK_URL) this@SecondScreenService.url = u
                    }
                }
                isFocusable = true; isFocusableInTouchMode = true
            }
            root.addView(web, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
            setContentView(root)
            web.requestFocus()
        }
    }

    private fun startForegroundNow() {
        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "Second screen", NotificationManager.IMPORTANCE_LOW))
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val n: Notification = Notification.Builder(this, CHANNEL)
            .setContentTitle("Second screen is on")
            .setContentText("The DiaGauge display is running its own screen")
            .setSmallIcon(R.drawable.ic_mirror)
            .setContentIntent(open)
            .setOngoing(true)
            .build()
        if (Build.VERSION.SDK_INT >= 29) startForeground(2, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE)
        else startForeground(2, n)
    }

    override fun onDestroy() {
        pump.stop()
        runCatching { screen?.web?.destroy() }
        runCatching { screen?.dismiss() }
        runCatching { display?.release() }
        runCatching { reader?.close() }
        instance = null
        super.onDestroy()
    }
}

/** A clock face for when nothing else is on: a sensible thing for an idle second screen to show. */
private const val CLOCK_PAGE = """<!doctype html><html><head><meta name="viewport" content="width=800">
<style>html,body{margin:0;height:100%;background:#0a0e14;color:#e8eef4;font-family:sans-serif;display:flex;align-items:center;justify-content:center;flex-direction:column}
#t{font-size:180px;font-weight:700;letter-spacing:4px}#d{font-size:34px;color:#7a8a9a;margin-top:6px}#s{color:#3cc8be}</style></head>
<body><div id="t"></div><div id="d"></div><script>
function f(){var n=new Date(),h=n.getHours(),m=n.getMinutes();
document.getElementById('t').innerHTML=h+'<span id="s">:</span>'+(m<10?'0':'')+m;
document.getElementById('d').textContent=n.toLocaleDateString(undefined,{weekday:'long',month:'long',day:'numeric'});}
f();setInterval(f,1000);</script></body></html>"""
