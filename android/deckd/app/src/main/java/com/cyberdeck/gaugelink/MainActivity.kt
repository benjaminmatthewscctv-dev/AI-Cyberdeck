package com.cyberdeck.gaugelink

import android.Manifest
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ImageDecoder
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import android.media.projection.MediaProjectionManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.KeyEvent
import android.view.MotionEvent
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

private val Bg = Color(0xFF0A0E14)
private val Panel = Color(0xFF151C26)
private val Accent = Color(0xFF3CC8BE)
private val Dim = Color(0xFF7A8A9A)
private val Ok = Color(0xFF46D26E)
private val Warn = Color(0xFFF0B432)
private val Bad = Color(0xFFE14646)

class MainActivity : ComponentActivity() {

    private val actionPermission get() = "$packageName.USB_PERMISSION"
    private lateinit var usb: UsbManager

    // connection
    private val state = mutableStateOf("Looking for the display…")
    private val connected = mutableStateOf(false)
    private val vitals = mutableStateOf("")
    @Volatile private var connecting = false

    // mirroring
    private val mirroring = mutableStateOf(false)
    private val mirrorStatus = mutableStateOf("")
    private val mirrorFps = mutableFloatStateOf(0f)
    private val rotate = mutableStateOf(false)
    private val scale = mutableStateOf(Frames.ScaleMode.FILL)
    private val fps = mutableFloatStateOf(6f)

    // second screen
    private val second = mutableStateOf(false)
    private val secondStatus = mutableStateOf("")
    private val secondFps = mutableFloatStateOf(0f)
    private val secondTitle = mutableStateOf("")
    private val secondPreview = mutableStateOf<ImageBitmap?>(null)
    private val address = mutableStateOf("")
    private val typing = mutableStateOf("")
    private val zoom = mutableFloatStateOf(110f)

    // display controls
    private val backlight = mutableFloatStateOf(3f)
    private val limitBrightness = mutableStateOf(true)

    // route: this phone's USB, the gauge on deckhub (the Pi) over WiFi, or the gauge link (the Nano in the display) over WiFi
    private val route = mutableStateOf(Display.Route.USB)
    private val deckhubToken = mutableStateOf("")
    private val deckhubHost = mutableStateOf("")
    private val takingOver = mutableStateOf(false)
    private val linkHost = mutableStateOf("")

    // gauge link: its status, and updates through it
    private val linkStatus = mutableStateOf("")
    private val linkBusy = mutableStateOf(false)
    private val linkMsg = mutableStateOf("")
    private val linkProgress = mutableIntStateOf(-1)
    private val linkImg = mutableStateOf<ByteArray?>(null)
    private val linkImgLabel = mutableStateOf("")
    @Volatile private var linkImgCode: Int? = null
    private val linkUrl = mutableStateOf("")
    private val linkSelfMsg = mutableStateOf("")
    // the gauge link's Nano ESP32 on this phone's USB (EspRom / NanoUsb)
    private val nanoBusy = mutableStateOf(false)
    private val nanoMsg = mutableStateOf("")
    private val nanoProgress = mutableIntStateOf(-1)
    private val nanoImgName = mutableStateOf<String?>(null)
    private var nanoImg: ByteArray? = null
    private val nanoUrl = mutableStateOf("")
    private val linkJob = mutableStateOf("")
    @Volatile private var linkHttpHost: String? = null     // the address /status last answered on

    // vehicle
    private val vSupported = mutableStateOf<Boolean?>(null)
    private val vChannels = mutableStateListOf<VehicleData.Channel>()
    private val vValues = mutableStateOf<Map<String, Double>>(emptyMap())
    private val vObd = mutableStateOf<Int?>(null)
    private val vObdLine = mutableStateOf("")
    private val vLock = mutableStateOf(false)
    private val vLockOn = mutableStateOf(true)
    private val vImperial = mutableStateOf(false)
    private val vGauges = mutableStateListOf<String>()
    private val vMsg = mutableStateOf("")
    private val vShowSignals = mutableStateOf(false)
    private val sig = mutableStateOf(VehicleData.Signal("", "", "", "8", false, false, "1", "0", "", "0", "100", ""))
    @Volatile private var vProbing = false
    private val notifyOn = mutableStateOf(false)
    private val notifyPermitted = mutableStateOf(false)
    private val cardText = mutableStateOf("Hello from my phone")
    private val command = mutableStateOf("")
    private val log = mutableStateListOf<String>()

    // updates
    private val release = mutableStateOf<Updater.Release?>(null)
    private val updateMsg = mutableStateOf("")
    private val updateProgress = mutableIntStateOf(-1)
    private val updateUrl = mutableStateOf("")

    // display firmware
    private val displayFw = mutableStateOf<Identity?>(null)
    private val fwRelease = mutableStateOf<DisplayFirmware.Release?>(null)
    private val fwSaved = mutableStateOf<String?>(null)
    private val fwSavedCode = mutableIntStateOf(0)
    private val fwMsg = mutableStateOf("")
    private val fwProgress = mutableIntStateOf(-1)
    private val fwBusy = mutableStateOf(false)
    private val fwAuto = mutableStateOf(false)
    @Volatile private var fwExpect: Int? = null          // build the display should report after it restarts, when known
    @Volatile private var fwRebooting = false
    @Volatile private var fwSawDetach = false
    private var lastFwCheck = System.currentTimeMillis()

    private val projection = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { r ->
        val data = r.data
        if (r.resultCode == RESULT_OK && data != null) startMirror(r.resultCode, data) else note("Screen capture was not allowed")
    }
    private val photo = registerForActivityResult(ActivityResultContracts.PickVisualMedia()) { uri -> uri?.let { sendPhoto(it) } }
    private val notifications = registerForActivityResult(ActivityResultContracts.RequestPermission()) { }
    private val fwFile = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri -> uri?.let { flashFromFile(it) } }
    private val linkFwFile = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri -> uri?.let { linkLoadFile(it) } }
    private val linkSelfFile = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri -> uri?.let { linkSelfUpdate(it) } }
    private val nanoFile = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri -> uri?.let { nanoLoadFile(it) } }

    private val receiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            when (intent.action) {
                actionPermission ->
                    if (intent.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false)) connect()
                    else setState("USB permission was declined - tap Connect to ask again")
                UsbManager.ACTION_USB_DEVICE_DETACHED -> {
                    val dev = usbDevice(intent)
                    if (dev == null || (dev.vendorId == GaugeLink.VID && dev.productId == GaugeLink.PID)) {
                        stopMirror(); stopSecond(); GaugeLink.close(); connected.value = false; vitals.value = ""
                        if (fwRebooting || fwBusy.value) { fwSawDetach = true; setState("Display restarting with its new firmware…") }
                        else { setState("Display unplugged"); displayFw.value = null }
                    }
                }
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        usb = getSystemService(Context.USB_SERVICE) as UsbManager
        val filter = IntentFilter().apply { addAction(actionPermission); addAction(UsbManager.ACTION_USB_DEVICE_DETACHED) }
        ContextCompat.registerReceiver(this, receiver, filter, ContextCompat.RECEIVER_NOT_EXPORTED)
        address.value = getPreferences(0).getString("address", "") ?: ""
        updateUrl.value = Updater.customUrl(this)
        getSharedPreferences("deckhub", 0).let { p ->
            deckhubToken.value = p.getString("token", "") ?: ""; deckhubHost.value = p.getString("host", "") ?: ""
            linkHost.value = p.getString("link_host", "") ?: ""; linkUrl.value = p.getString("link_fw_url", "") ?: ""
            nanoUrl.value = p.getString("nano_fw_url", "") ?: ""
            val saved = p.getString("route", "USB")
            route.value = Display.Route.entries.firstOrNull { it.name == saved } ?: Display.Route.USB
            Display.route = route.value
        }
        getSharedPreferences("vehicle", 0).let { p -> vImperial.value = p.getBoolean("imperial", false); vLockOn.value = p.getBoolean("lock", true) }
        // the gauge link's frame service goes through the WiFi network the gauge is on (see GaugeLinkHttp.networkFor)
        val app = applicationContext
        LinkFrames.connector = { h, port, t -> GaugeLinkHttp.socket(app, h, port, t) }
        fwAuto.value = DisplayFirmware.autoUpdate(this)
        notifyOn.value = NotifyForwarder.enabled(this)
        DisplayFirmware.cached(this)?.first?.let { fwSaved.value = it.name; fwSavedCode.intValue = it.code }
        setContent { Screen() }
        startVehiclePolling()
        connect()
        if (route.value == Display.Route.LINK) { setState("Connect to the gauge link when this phone is on its WiFi or hotspot"); refreshLinkStatus() }
        if (System.currentTimeMillis() - Updater.lastCheck(this) > 6 * 3600_000L) checkUpdates(quiet = true)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        if (intent.action == UsbManager.ACTION_USB_DEVICE_ATTACHED) {        // plugged in while the app was open
            val d = usbDevice(intent)
            if (d != null && (NanoUsb.isSketch(d) || NanoUsb.isRom(d))) { if (!nanoBusy.value) nanoMsg.value = "Gauge link Nano connected over USB - pick its firmware below" }
            else connect()
        }
    }

    override fun onResume() {
        super.onResume()
        notifyPermitted.value = NotifyForwarder.permitted(this)     // may have just been granted in system settings
        if (!connected.value && !fwRebooting) connect()
    }

    override fun onDestroy() {
        runCatching { unregisterReceiver(receiver) }
        // leaving the app lets go of the display (so its WiFi link comes back), unless something still drives it in the background
        if (isFinishing && !MirrorService.running && !SecondScreenService.running && !NotifyForwarder.enabled(this) && !fwBusy.value) GaugeLink.close()
        // the same for deckhub: nothing left streaming, so the Pi's desktop gets the gauge back (off the main thread: it is a socket write)
        if (isFinishing && Deckhub.isOpen && !MirrorService.running && !SecondScreenService.running) Thread { Deckhub.release() }.start()
        if (isFinishing && LinkFrames.isOpen && !MirrorService.running && !SecondScreenService.running && !NotifyForwarder.enabled(this)) Thread { LinkFrames.release() }.start()
        super.onDestroy()
    }

    // ---------------------------------------------------------------- connection

    @Suppress("DEPRECATION")
    private fun usbDevice(i: Intent): UsbDevice? =
        if (Build.VERSION.SDK_INT >= 33) i.getParcelableExtra(UsbManager.EXTRA_DEVICE, UsbDevice::class.java) else i.getParcelableExtra(UsbManager.EXTRA_DEVICE)

    private fun setState(s: String) { state.value = s }
    private fun note(s: String) {
        val t = SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(Date())
        log.add(0, "$t  $s"); while (log.size > 60) log.removeAt(log.size - 1)
    }

    private fun connect() {
        if (route.value != Display.Route.USB) return                 // deckhub and the gauge link are taken on purpose, with their own buttons
        if (GaugeLink.isOpen) { connected.value = true; return }
        if (connecting) return                                  // onCreate and onResume both land here on launch
        val dev = GaugeLink.find(usb)
        if (dev == null) { connected.value = false; setState("Display not found - connect it to this phone with a USB-C OTG cable"); return }
        if (!usb.hasPermission(dev)) {
            val flags = if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0
            val pi = PendingIntent.getBroadcast(this, 0, Intent(actionPermission).setPackage(packageName), flags)
            usb.requestPermission(dev, pi)
            setState("Allow USB access to the display…")
            return
        }
        setState("Connecting…")
        connecting = true
        lifecycleScope.launch(Dispatchers.IO) {
            val err = try { GaugeLink.open(usb, dev) } finally { connecting = false }
            // A phone supplies less power than a hub, and this panel drops off USB near full brightness.
            val dimmed = err == null && limitBrightness.value && GaugeLink.command("b3") != null
            withContext(Dispatchers.Main) {
                if (err != null) { connected.value = false; setState(err); return@withContext }
                connected.value = true; setState("Connected to the display")
                if (dimmed) backlight.floatValue = 3f
                note("connected")
                refreshVitals()
                readFirmware()
            }
        }
    }

    private fun sendCommand(cmd: String, label: String = cmd, then: ((String) -> Unit)? = null) {
        lifecycleScope.launch(Dispatchers.IO) {
            val reply = Display.command(cmd)
            withContext(Dispatchers.Main) {
                when {
                    reply == null -> { note("$label: no reply - is the display still connected?"); if (!Display.isOpen) connected.value = false }
                    else -> { note(if (reply.isEmpty()) "$label: ok" else "$label: ${reply.lines().first().take(120)}"); then?.invoke(reply) }
                }
            }
        }
    }

    private fun refreshVitals() = sendCommand("m", "vitals") { vitals.value = it.lines().firstOrNull { l -> l.startsWith("vitals") }?.removePrefix("vitals:")?.trim() ?: it.take(160) }

    private val busyWithScreen get() = mirroring.value || second.value

    // ---------------------------------------------------------------- pictures

    private fun sendBitmap(label: String, make: () -> Bitmap) {
        if (busyWithScreen) { note("Stop mirroring / the second screen first - it would cover this straight away"); return }
        lifecycleScope.launch(Dispatchers.IO) {
            val frame = Frames.compose(make(), mode = scale.value)
            val jpg = Frames.jpeg(frame, 82)
            val r = Display.sendFrame(jpg)
            withContext(Dispatchers.Main) {
                note(if (r.ok) "$label shown (${jpg.size / 1024} KB, ${r.millis} ms)" else "$label failed: ${r.error}")
            }
        }
    }

    private fun sendPhoto(uri: Uri) = sendBitmap("photo") { decode(uri) }

    private fun decode(uri: Uri): Bitmap =
        if (Build.VERSION.SDK_INT >= 28) {
            // ImageDecoder applies the photo's EXIF rotation; software allocation so it can be drawn onto our canvas
            ImageDecoder.decodeBitmap(ImageDecoder.createSource(contentResolver, uri)) { dec, info, _ ->
                val s = maxOf(1, maxOf(info.size.width, info.size.height) / 1600)
                dec.setTargetSize(info.size.width / s, info.size.height / s)
                dec.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
            }
        } else {
            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            contentResolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, bounds) }
            val opts = BitmapFactory.Options().apply { inSampleSize = maxOf(1, maxOf(bounds.outWidth, bounds.outHeight) / 1600) }
            contentResolver.openInputStream(uri)!!.use { BitmapFactory.decodeStream(it, null, opts)!! }
        }

    // ---------------------------------------------------------------- mirroring

    private fun askNotifications() {
        if (Build.VERSION.SDK_INT >= 33 && ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            notifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    private fun askToMirror() {
        if (!connected.value) { note("Connect the display first"); return }
        stopSecond()
        askNotifications()
        val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
        projection.launch(mpm.createScreenCaptureIntent())
    }

    private fun startMirror(code: Int, data: Intent) {
        val i = Intent(this, MirrorService::class.java)
            .putExtra(MirrorService.EXTRA_CODE, code)
            .putExtra(MirrorService.EXTRA_DATA, data)
            .putExtra(MirrorService.EXTRA_ROTATE, rotate.value)
            .putExtra(MirrorService.EXTRA_MODE, scale.value.name)
            .putExtra(MirrorService.EXTRA_FPS, fps.floatValue.toInt())
            .putExtra(MirrorService.EXTRA_QUALITY, 65)
        ContextCompat.startForegroundService(this, i)
        mirroring.value = true
        note("mirroring started at up to ${fps.floatValue.toInt()} fps")
    }

    private fun stopMirror() {
        if (!mirroring.value && !MirrorService.running) return
        stopService(Intent(this, MirrorService::class.java))
        mirroring.value = false
        note("mirroring stopped")
    }

    // ---------------------------------------------------------------- second screen

    private fun startSecond() {
        if (!connected.value) { note("Connect the display first"); return }
        stopMirror()
        askNotifications()
        val i = Intent(this, SecondScreenService::class.java)
            .putExtra(SecondScreenService.EXTRA_URL, address.value.ifBlank { SecondScreenService.CLOCK_URL })
        ContextCompat.startForegroundService(this, i)
        second.value = true
        note("second screen started")
    }

    private fun stopSecond() {
        if (!second.value && !SecondScreenService.running) return
        stopService(Intent(this, SecondScreenService::class.java))
        second.value = false; secondPreview.value = null
        note("second screen stopped")
    }

    private fun go(url: String) {
        address.value = url
        getPreferences(0).edit().putString("address", url).apply()
        SecondScreenService.instance?.load(url) ?: startSecond()
    }

    // ---------------------------------------------------------------- display firmware

    private fun noteLater(s: String) = runOnUiThread { note(s) }

    /** Asks the display what it runs. Also where an update is confirmed: the display reports its build once it is back. */
    private fun readFirmware() {
        lifecycleScope.launch(Dispatchers.IO) {
            val id = Display.identify()
            withContext(Dispatchers.Main) {
                displayFw.value = id
                vehicleSetup(id)
                if (fwRebooting) {
                    fwRebooting = false; fwBusy.value = false
                    val want = fwExpect; fwExpect = null
                    fwMsg.value = when {
                        id == null -> "The display restarted but does not report a version - it is running firmware older than 1.0"
                        want != null && id.code != want -> "The display restarted on ${id.version} (build ${id.code}), not build $want - the update did not take. Its previous firmware is intact."
                        else -> "Display updated: now running firmware ${id.version} (build ${id.code})"
                    }
                    note(fwMsg.value)
                } else if (fwAuto.value && !fwBusy.value && route.value == Display.Route.USB) checkFirmware(autoInstall = true)
            }
        }
    }

    private fun checkFirmware(autoInstall: Boolean = false) {
        if (!autoInstall) fwMsg.value = "Checking deckhub for display firmware…"
        lifecycleScope.launch(Dispatchers.IO) {
            val r = runCatching { DisplayFirmware.check(this@MainActivity) }
            withContext(Dispatchers.Main) {
                r.onSuccess { rel ->
                    fwRelease.value = rel
                    val newer = rel.code > (displayFw.value?.code ?: 0)   // firmware too old to report a build is older than any release
                    if (!autoInstall || newer) fwMsg.value = if (newer) "Display firmware ${rel.name} is available" else "The display's firmware is up to date"
                    if (autoInstall && newer && route.value == Display.Route.USB && GaugeLink.isOpen && !fwBusy.value) {
                        note("installing display firmware ${rel.name} automatically")
                        installFirmware(rel)
                    }
                }.onFailure { e -> if (!autoInstall) fwMsg.value = e.message ?: "could not check for display firmware" }
            }
        }
    }

    private fun installFirmware(rel: DisplayFirmware.Release) {
        if (fwBusy.value) return
        fwBusy.value = true; fwProgress.intValue = 0; fwMsg.value = "Downloading firmware ${rel.name}…"
        lifecycleScope.launch(Dispatchers.IO) {
            val bytes = runCatching { DisplayFirmware.download(this@MainActivity, rel) { p -> fwProgress.intValue = p } }
            withContext(Dispatchers.Main) {
                fwBusy.value = false; fwProgress.intValue = -1
                bytes.onSuccess { fwSaved.value = rel.name; fwSavedCode.intValue = rel.code; flash(it, "firmware ${rel.name}", rel.code) }
                     .onFailure { fwMsg.value = it.message ?: "download failed" }
            }
        }
    }

    private fun flashSaved() {
        val (rel, bytes) = DisplayFirmware.cached(this) ?: run { fwMsg.value = "No firmware saved on this phone yet"; fwSaved.value = null; return }
        val running = displayFw.value?.code ?: 0
        // never step the display back: an older saved copy may be a build that was pulled (1.0 could not connect over USB)
        if (rel.code < running) { fwMsg.value = "The saved copy (${rel.name}) is older than what the display runs - not sent"; return }
        flash(bytes, "saved firmware ${rel.name}", rel.code)
    }

    private fun flashFromFile(uri: Uri) {
        lifecycleScope.launch(Dispatchers.IO) {
            val bytes = runCatching { DisplayFirmware.read(this@MainActivity, uri) }
            withContext(Dispatchers.Main) {
                bytes.onSuccess { flash(it, "the chosen file", null) }.onFailure { fwMsg.value = it.message ?: "could not read that file" }
            }
        }
    }

    /** Sends an image to the display. The display makes the final decision; this only refuses what the display would refuse anyway. */
    private fun flash(bytes: ByteArray, label: String, expectCode: Int?) {
        if (fwBusy.value) return
        FirmwareImage.problem(bytes, displayFw.value?.maxLen ?: Identity.DEFAULT_MAX)?.let { fwMsg.value = it; return }
        if (!GaugeLink.isOpen) { fwMsg.value = "Connect the display first"; return }
        stopMirror(); stopSecond()                                    // nothing else may talk to the display while it takes the image
        fwBusy.value = true; fwSawDetach = false; fwProgress.intValue = 0
        fwMsg.value = "Sending $label - the display keeps its current firmware until all of it has arrived and checked out"
        window.addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        lifecycleScope.launch(Dispatchers.IO) {
            val r = GaugeLink.exclusive { port ->
                Flasher(port) { noteLater(it) }.flash(bytes) { sent, total -> fwProgress.intValue = (sent * 100L / total).toInt() }
            }
            withContext(Dispatchers.Main) {
                fwProgress.intValue = -1
                window.clearFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                when {
                    r == null -> { fwBusy.value = false; fwMsg.value = "The display disconnected before the update started - nothing changed" }
                    r.stage == Flasher.Stage.PROGRAMMING || r.mayHaveStarted -> {
                        note("display: ${r.message}")
                        fwExpect = expectCode
                        fwMsg.value = "The display is writing its new firmware and will restart. DO NOT UNPLUG it for the next 10 seconds."
                        awaitRestart()
                    }
                    else -> { fwBusy.value = false; fwMsg.value = r.message; note("firmware: ${r.message}") }
                }
            }
        }
    }

    /** The display restarts after programming: wait for it to drop off USB and come back; readFirmware() then confirms the build. */
    private fun awaitRestart() {
        fwRebooting = true
        lifecycleScope.launch {
            GaugeLink.close(); connected.value = false
            setState("Display restarting with its new firmware…")
            val t0 = System.currentTimeMillis()
            var asked = false
            while (fwRebooting && System.currentTimeMillis() - t0 < 90_000) {
                delay(2000)
                // until it has dropped off USB the old device is still listed, and opening it would read the old firmware
                if (!fwSawDetach && System.currentTimeMillis() - t0 < 25_000) continue
                if (connected.value || connecting) continue              // readFirmware() on that connection finishes the job
                val dev = GaugeLink.find(usb) ?: continue
                if (usb.hasPermission(dev)) connect()
                else if (!asked) { asked = true; connect() }             // re-enumerated: Android may ask for USB access once more
            }
            if (fwRebooting) {
                fwRebooting = false; fwBusy.value = false
                fwMsg.value = "The display has not come back after 90 s. Unplug it and plug it in again; if its screen stays dark it needs the J1 cable to recover."
            }
        }
    }

    // ---------------------------------------------------------------- vehicle

    /**
     * Per connection: whether this display's firmware knows the vehicle commands (from its `H` identity), and if it does, what
     * channels it has. `probe = false` just forgets the last display.
     */
    private fun vehicleSetup(id: Identity?, probe: Boolean = true) {
        Vehicle.reset(); vValues.value = emptyMap(); vObd.value = null; vObdLine.value = ""; vMsg.value = ""; vLock.value = false
        if (!probe || !connected.value) { vSupported.value = null; vChannels.clear(); vGauges.clear(); return }
        val ok = VehicleData.supports(id)
        Vehicle.supported = ok; vSupported.value = ok
        if (ok) loadChannels()
    }

    /** Ck (labels, units, ranges), Cg (the gauge page) and Co (OBD state) - once per connection, and after signals change. */
    private fun loadChannels() {
        if (vProbing || Vehicle.supported != true) return
        vProbing = true
        lifecycleScope.launch(Dispatchers.IO) {
            val k: String?; val g: String?; val o: String?
            try {
                k = Display.command("Ck", 3000, 300)
                g = Display.command("Cg", 1500, 200)
                o = Display.command("Co", 1500, 200)
            } finally { vProbing = false }
            withContext(Dispatchers.Main) {
                val ch = VehicleData.parseChannels(k)
                vChannels.clear(); ch?.let { vChannels.addAll(it) }
                if (ch == null) vMsg.value = if (k == null) "No reply from the display - is it still connected?"
                                             else "The display did not list its channels (it answered: ${k.lines().firstOrNull()?.take(60)})"
                vGauges.clear(); vGauges.addAll(VehicleData.parseGaugeChannels(g, vChannels.map { it.key }.toSet()))
                for (c in vChannels) { if (vGauges.size >= 6) break; if (c.key !in vGauges) vGauges.add(c.key) }
                VehicleData.parseObd(o)?.let { vObdLine.value = it }
            }
        }
    }

    /** About twice a second while this screen is visible and a display with vehicle support is connected. */
    private fun startVehiclePolling() {
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                var misses = 0
                var lastCo = System.currentTimeMillis()
                while (true) {
                    if (connected.value && vSupported.value == true && !fwBusy.value && !linkBusy.value) {
                        val v = withContext(Dispatchers.IO) { Vehicle.poll() }
                        if (v != null) {
                            misses = 0; vValues.value = v.values; vObd.value = v.obd; vLock.value = Vehicle.lock
                            if (vMsg.value.startsWith("No values")) vMsg.value = ""
                        } else if (++misses == 4) vMsg.value = "No values from the display - it did not answer Cv"
                        val now = System.currentTimeMillis()
                        if (now - lastCo > 10_000) {
                            lastCo = now
                            VehicleData.parseObd(withContext(Dispatchers.IO) { Display.command("Co", 1200, 150) })?.let { vObdLine.value = it }
                        }
                    }
                    delay(500)
                }
            }
        }
    }

    private val vehicleReady get() = connected.value && vSupported.value == true

    private fun setImperial(on: Boolean) {
        vImperial.value = on
        getSharedPreferences("vehicle", 0).edit().putBoolean("imperial", on).apply()
        if (vehicleReady) sendCommand(if (on) "Cu1" else "Cu0", "gauge page units")      // the gauge page shows what the phone shows
    }

    private fun setObd(on: Boolean) {
        if (!vehicleReady) return
        vObd.value = if (on) 1 else 0
        sendCommand(if (on) "Co1" else "Co0", if (on) "OBD on" else "OBD off") { r -> VehicleData.parseObd(r)?.let { vObdLine.value = it } }
    }

    private fun setDriveLock(on: Boolean) {
        vLockOn.value = on
        getSharedPreferences("vehicle", 0).edit().putBoolean("lock", on).apply()
        if (vehicleReady) sendCommand(if (on) "Cl1" else "Cl0", "drive lock")
    }

    private fun applyGauges() {
        if (vGauges.size < 6) { vMsg.value = "Pick all six gauges first"; return }
        sendCommand("Cg " + vGauges.take(6).joinToString(","), "gauge page channels")   // the display saves it itself; `x` would also move its start page
    }

    private fun addSignal() {
        val (problem, cmd) = VehicleData.addCommand(sig.value)
        if (problem != null || cmd == null) { vMsg.value = problem ?: "that signal is not complete"; return }
        vMsg.value = ""
        sendCommand(cmd, "add ${sig.value.key.trim()}") { loadChannels() }
    }

    private fun removeSignal(key: String) = sendCommand("Cr $key", "remove $key") { loadChannels() }

    // ---------------------------------------------------------------- gauge link: status and updates over WiFi

    private fun keepScreenOn(on: Boolean) = runOnUiThread {
        if (on) window.addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else window.clearFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }

    /** Addresses to try for the link's HTTP API, best guess first. */
    private fun linkHosts(): List<String> =
        (listOfNotNull(LinkFrames.host, linkHttpHost, linkHost.value.takeIf { it.isNotBlank() }) + LinkFrames.defaultHosts).distinct()

    /** GET /status from whichever address answers, remembering it. Blocking. */
    private fun linkStatusNow(): GaugeLinkHttp.Status {
        var last: Exception? = null
        for (h in linkHosts()) {
            try { return GaugeLinkHttp.parseStatus(GaugeLinkHttp.status(this, h, 4000)).also { linkHttpHost = h } }
            catch (e: Exception) { last = e }
        }
        GaugeLinkHttp.discover(this, 4000)?.let { h ->
            runCatching { GaugeLinkHttp.parseStatus(GaugeLinkHttp.status(this, h, 4000)) }.getOrNull()?.let { linkHttpHost = h; return it }
        }
        throw last ?: GaugeLinkHttp.LinkException("the gauge link did not answer")
    }

    private fun refreshLinkStatus() {
        lifecycleScope.launch(Dispatchers.IO) {
            val r = runCatching { linkStatusNow() }
            withContext(Dispatchers.Main) {
                r.onSuccess { st -> linkStatus.value = st.summary() + if (st.jobRunning) "\nbusy: ${st.jobState}" else "" }
                 .onFailure { linkStatus.value = it.message ?: "the gauge link did not answer" }
            }
        }
    }

    /** Every source ends here: the same checks as before a USB update, so a wrong file never reaches the link. */
    private fun linkLoad(bytes: ByteArray, label: String, code: Int?) {
        FirmwareImage.problem(bytes, displayFw.value?.maxLen ?: Identity.DEFAULT_MAX)?.let { linkMsg.value = it; linkImg.value = null; return }
        linkImg.value = bytes; linkImgLabel.value = label; linkImgCode = code
        linkMsg.value = "Ready to send $label (${bytes.size / 1024} KB, CRC " + "%08X".format(FirmwareImage.crc32(bytes)) + ")"
    }

    private fun linkLoadFile(uri: Uri) {
        lifecycleScope.launch(Dispatchers.IO) {
            val bytes = runCatching { DisplayFirmware.read(this@MainActivity, uri) }
            withContext(Dispatchers.Main) {
                bytes.onSuccess { linkLoad(it, "the chosen file", null) }.onFailure { linkMsg.value = it.message ?: "could not read that file" }
            }
        }
    }

    private fun linkLoadSaved() {
        val (rel, bytes) = DisplayFirmware.cached(this) ?: run { linkMsg.value = "No firmware saved on this phone yet"; fwSaved.value = null; return }
        // never step the display back: an older saved copy may be a build that was pulled
        if (rel.code < (displayFw.value?.code ?: 0)) { linkMsg.value = "The saved copy (${rel.name}) is older than what the display runs - not used"; return }
        linkLoad(bytes, "saved firmware ${rel.name}", rel.code)
    }

    private fun linkLoadDeckhub(rel: DisplayFirmware.Release) {
        linkBusy.value = true; linkProgress.intValue = 0; linkMsg.value = "Downloading firmware ${rel.name} from deckhub…"
        lifecycleScope.launch(Dispatchers.IO) {
            val bytes = runCatching { DisplayFirmware.download(this@MainActivity, rel) { p -> linkProgress.intValue = p } }
            withContext(Dispatchers.Main) {
                linkBusy.value = false; linkProgress.intValue = -1
                bytes.onSuccess { fwSaved.value = rel.name; fwSavedCode.intValue = rel.code; linkLoad(it, "firmware ${rel.name}", rel.code) }
                     .onFailure { linkMsg.value = it.message ?: "download failed" }
            }
        }
    }

    private fun linkLoadUrl() {
        val url = linkUrl.value.trim()
        getSharedPreferences("deckhub", 0).edit().putString("link_fw_url", url).apply()
        linkBusy.value = true; linkProgress.intValue = 0; linkMsg.value = "Downloading $url…"
        lifecycleScope.launch(Dispatchers.IO) {
            val bytes = runCatching { GaugeLinkHttp.download(url) { p -> linkProgress.intValue = p } }
            withContext(Dispatchers.Main) {
                linkBusy.value = false; linkProgress.intValue = -1
                bytes.onSuccess { linkLoad(it, url.substringAfterLast('/').ifBlank { "the download" }, null) }
                     .onFailure { linkMsg.value = it.message ?: "download failed" }
            }
        }
    }

    /**
     * Before anything is sent the phone lets go of the frame service: while a phone holds it the link's serial line to the display
     * runs at 2 Mbaud for frames, and the update job needs that line to itself.
     */
    private suspend fun linkLetGo() {
        withContext(Dispatchers.Main) { stopMirror(); stopSecond() }
        LinkFrames.release()
        withContext(Dispatchers.Main) { connected.value = false; vitals.value = ""; vehicleSetup(null, probe = false); setState("Released the gauge for the update") }
    }

    /** Follows the link's job on /status until it is idle, showing its words and progress. Blocking; null if the link never answered. */
    private suspend fun followJob(): GaugeLinkHttp.Status? {
        delay(1000)
        val t0 = System.currentTimeMillis()
        var last: GaugeLinkHttp.Status? = null
        while (System.currentTimeMillis() - t0 < 8 * 60_000L) {
            val host = linkHttpHost ?: linkHosts().first()
            // the link may be too busy with the display to answer, or the WiFi blips: keep asking
            val st = runCatching { GaugeLinkHttp.parseStatus(GaugeLinkHttp.status(this, host, 5000)) }.getOrNull()
            if (st == null) { delay(2000); continue }
            last = st
            withContext(Dispatchers.Main) {
                linkProgress.intValue = if (st.jobRunning) st.jobPercent else -1
                linkJob.value = st.jobState + if (st.jobPercent >= 0 && st.jobRunning) "  ${st.jobPercent}%" else ""
            }
            if (!st.jobRunning) return st
            delay(1500)
        }
        return last
    }

    private fun linkFlash(bootloader: Boolean) {
        val img = linkImg.value ?: run { linkMsg.value = "Choose the firmware to send first"; return }
        if (linkBusy.value) return
        FirmwareImage.problem(img, displayFw.value?.maxLen ?: Identity.DEFAULT_MAX)?.let { linkMsg.value = it; return }
        if (deckhubToken.value.isBlank()) { linkMsg.value = "Enter the deck token first (under Display)"; return }
        val label = linkImgLabel.value; val expect = linkImgCode; val token = deckhubToken.value
        linkBusy.value = true; linkProgress.intValue = 0; linkJob.value = ""
        linkMsg.value = "Sending $label to the gauge link - nothing changes until all of it has arrived and checked out"
        keepScreenOn(true)
        lifecycleScope.launch(Dispatchers.IO) {
            linkLetGo()
            val sent = runCatching {
                val host = linkStatusNow().let { linkHttpHost!! }
                GaugeLinkHttp.post(this@MainActivity, host, if (bootloader) "/display/flash-bootloader" else "/display/flash", token, img, 120_000) { p ->
                    linkProgress.intValue = p
                }
            }
            if (sent.isFailure) {
                withContext(Dispatchers.Main) {
                    linkBusy.value = false; linkProgress.intValue = -1; keepScreenOn(false)
                    linkMsg.value = (sent.exceptionOrNull()?.message ?: "the upload failed") + " - the display keeps its current firmware"
                }
                return@launch
            }
            withContext(Dispatchers.Main) {
                note("gauge link: ${sent.getOrNull()?.message}")
                linkMsg.value = "The gauge link is updating the display. DO NOT switch the ignition off or unplug the gauge until this says it is done."
            }
            val st = followJob()
            withContext(Dispatchers.Main) {
                linkBusy.value = false; linkProgress.intValue = -1; keepScreenOn(false)
                val ok = st != null && !st.jobRunning && GaugeLinkHttp.jobSucceeded(st.jobState)
                if (st != null && st.displayVersion.isNotBlank())
                    displayFw.value = Identity(st.displayVersion, st.displayCode, displayFw.value?.maxLen ?: Identity.DEFAULT_MAX, "")
                linkMsg.value = when {
                    st == null -> "Lost touch with the gauge link during the update. Keep the gauge powered, wait a minute, then tap Check the link - it says how it ended."
                    st.jobRunning -> "Still working after 8 minutes: ${st.jobState}. Keep the gauge powered and check again in a while."
                    st.jobState.startsWith("restored") -> "The new firmware did not start, so the link put back the known-good firmware: ${st.jobState}"
                    ok && expect != null && st.displayCode != expect ->
                        "The display restarted on ${st.displayVersion} (build ${st.displayCode}), not build $expect - the update did not take. Its previous firmware is intact."
                    ok -> "Display updated: now running ${st.displayVersion} (build ${st.displayCode})"
                    else -> "The update did not finish: ${st.jobState}"
                }
                note(linkMsg.value)
                refreshLinkStatus()
                if (ok) linkConnect()                                     // take the gauge back, as before the update
            }
        }
    }

    /** Recover (the kept known-good image, through the bootloader) or reset: no body, then follow the job. */
    private fun linkRun(path: String, what: String) {
        if (linkBusy.value) return
        if (deckhubToken.value.isBlank()) { linkMsg.value = "Enter the deck token first (under Display)"; return }
        val token = deckhubToken.value
        linkBusy.value = true; linkJob.value = ""; linkMsg.value = "$what…"
        keepScreenOn(true)
        lifecycleScope.launch(Dispatchers.IO) {
            linkLetGo()
            val r = runCatching { linkStatusNow(); GaugeLinkHttp.post(this@MainActivity, linkHttpHost!!, path, token, null, 20_000) }
            val st = if (r.isSuccess) followJob() else null
            withContext(Dispatchers.Main) {
                linkBusy.value = false; linkProgress.intValue = -1; keepScreenOn(false)
                linkMsg.value = r.exceptionOrNull()?.message ?: st?.jobState?.let { "Done: $it" } ?: "Lost touch with the gauge link - tap Check the link"
                note("gauge link: ${linkMsg.value}")
                refreshLinkStatus()
            }
        }
    }

    private fun readLimited(uri: Uri, limit: Int): ByteArray =
        contentResolver.openInputStream(uri)?.use { input ->
            val out = java.io.ByteArrayOutputStream(); val buf = ByteArray(32 * 1024); var n: Int
            while (input.read(buf).also { n = it } > 0) {
                out.write(buf, 0, n)
                if (out.size() > limit) throw IllegalStateException("that file is far too large to be firmware")
            }
            out.toByteArray()
        } ?: throw IllegalStateException("could not open that file")

    /** The Nano's own sketch (gauge_link.ino.bin) to POST /link/update; it installs to its other OTA slot and restarts. */
    private fun linkSelfUpdate(uri: Uri) {
        if (linkBusy.value) return
        if (deckhubToken.value.isBlank()) { linkSelfMsg.value = "Enter the deck token first (under Display)"; return }
        val token = deckhubToken.value
        linkBusy.value = true; linkProgress.intValue = -1; linkSelfMsg.value = "Reading the file…"
        lifecycleScope.launch(Dispatchers.IO) {
            suspend fun done(msg: String) = withContext(Dispatchers.Main) { linkBusy.value = false; linkProgress.intValue = -1; keepScreenOn(false); linkSelfMsg.value = msg }
            val bytes = runCatching { readLimited(uri, 4 * 1024 * 1024) }.getOrElse { done(it.message ?: "could not read that file"); return@launch }
            GaugeLinkHttp.linkImageProblem(bytes)?.let { done(it); return@launch }
            val before = runCatching { linkStatusNow() }.getOrElse { done(it.message ?: "the gauge link did not answer"); return@launch }
            if (before.jobRunning) { done("The link is busy (${before.jobState}) - wait for that to finish"); return@launch }
            keepScreenOn(true)
            linkLetGo()
            withContext(Dispatchers.Main) { linkSelfMsg.value = "Sending the link's new firmware (${bytes.size / 1024} KB)…"; linkProgress.intValue = 0 }
            val r = runCatching { GaugeLinkHttp.post(this@MainActivity, linkHttpHost!!, "/link/update", token, bytes, 90_000) { p -> linkProgress.intValue = p } }
            if (r.isFailure) { done((r.exceptionOrNull()?.message ?: "the upload failed") + " - the link keeps its current firmware"); return@launch }
            withContext(Dispatchers.Main) {
                linkProgress.intValue = -1
                linkSelfMsg.value = "The link took it and is restarting - waiting for it to come back (the phone may take a moment to rejoin its WiFi)…"
            }
            delay(5000)
            val t0 = System.currentTimeMillis()
            var after: GaugeLinkHttp.Status? = null
            while (after == null && System.currentTimeMillis() - t0 < 120_000) {
                after = runCatching { linkStatusNow() }.getOrNull()
                if (after == null) delay(2000)
            }
            val a = after
            done(when {
                a == null -> "The link has not answered for 2 minutes. Check the phone is back on the gauge's WiFi (or the gauge on the hotspot), then tap Check the link."
                a.link == before.link -> "The gauge link is back, still reporting ${a.link} - if you expected a new version, check LINK_VERSION in the build you sent"
                else -> "The gauge link is back, now running ${a.link} (was ${before.link})"
            })
            withContext(Dispatchers.Main) { note("gauge link: ${linkSelfMsg.value}"); refreshLinkStatus() }
        }
    }

    // ---------------------------------------------------------------- the gauge link's Nano ESP32 over USB

    private fun nanoLoadFile(uri: Uri) {
        lifecycleScope.launch(Dispatchers.IO) {
            val r = runCatching { readLimited(uri, 4 * 1024 * 1024) }
            withContext(Dispatchers.Main) { nanoTake(r.getOrNull(), r.exceptionOrNull()?.message, uri.lastPathSegment?.substringAfterLast('/') ?: "file") }
        }
    }

    private fun nanoLoadUrl() {
        val url = nanoUrl.value.trim(); if (url.isBlank()) return
        getSharedPreferences("deckhub", 0).edit().putString("nano_fw_url", url).apply()
        nanoBusy.value = true; nanoMsg.value = "Downloading…"
        lifecycleScope.launch(Dispatchers.IO) {
            val r = runCatching { GaugeLinkHttp.download(url, 4 * 1024 * 1024) { p -> nanoProgress.intValue = p } }
            withContext(Dispatchers.Main) { nanoBusy.value = false; nanoProgress.intValue = -1; nanoTake(r.getOrNull(), r.exceptionOrNull()?.message, url.substringAfterLast('/')) }
        }
    }

    private fun nanoTake(bytes: ByteArray?, err: String?, name: String) {
        if (bytes == null) { nanoMsg.value = err ?: "could not read that file"; return }
        EspRom.appImageProblem(bytes)?.let { nanoMsg.value = it; nanoImg = null; nanoImgName.value = null; return }
        nanoImg = bytes; nanoImgName.value = "$name (${bytes.size / 1024} KB)"
        nanoMsg.value = "Ready: plug the Nano's USB-C into this phone and tap Flash the Nano"
    }

    /** Asks for USB access to one device and waits for the answer (the Nano becomes a new device when it restarts into its ROM). */
    private suspend fun usbAccess(dev: UsbDevice): Boolean {
        if (usb.hasPermission(dev)) return true
        val action = "$packageName.NANO_PERMISSION"
        val answer = kotlinx.coroutines.CompletableDeferred<Boolean>()
        val r = object : BroadcastReceiver() {
            override fun onReceive(c: Context, i: Intent) { answer.complete(i.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false)) }
        }
        ContextCompat.registerReceiver(this, r, IntentFilter(action), ContextCompat.RECEIVER_NOT_EXPORTED)
        try {
            val flags = if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0
            usb.requestPermission(dev, PendingIntent.getBroadcast(this, 1, Intent(action).setPackage(packageName), flags))
            return kotlinx.coroutines.withTimeoutOrNull(60_000) { answer.await() } ?: false
        } finally { runCatching { unregisterReceiver(r) } }
    }

    private fun nanoFlash() {
        val img = nanoImg ?: return
        if (nanoBusy.value) return
        nanoBusy.value = true; nanoProgress.intValue = -1; keepScreenOn(true)
        lifecycleScope.launch(Dispatchers.IO) {
            suspend fun say(m: String) = withContext(Dispatchers.Main) { nanoMsg.value = m }
            suspend fun done(m: String) = withContext(Dispatchers.Main) { nanoBusy.value = false; nanoProgress.intValue = -1; keepScreenOn(false); nanoMsg.value = m; note("nano: $m") }
            try {
                var rom = NanoUsb.findRom(usb)
                if (rom == null) {
                    val sketch = NanoUsb.findSketch(usb)
                        ?: return@launch done("No Nano on this phone's USB. Plug its USB-C in with an OTG cable (the display can stay powered). " +
                                              "If its sketch is broken: bridge B1 to GND, tap its reset button, then try again.")
                    say("Allow USB access to the Nano…")
                    if (!usbAccess(sketch)) return@launch done("USB access to the Nano was declined")
                    say("Restarting the Nano into its bootloader…")
                    NanoUsb.rebootToRom(usb, sketch)
                    val t0 = System.currentTimeMillis()
                    while (rom == null && System.currentTimeMillis() - t0 < 10_000) { delay(300); rom = NanoUsb.findRom(usb) }
                    if (rom == null) return@launch done("The Nano did not come back in bootloader mode. Bridge B1 to GND, tap its reset button, and try again.")
                }
                say("Allow USB access to the Nano's bootloader…")
                if (!usbAccess(rom)) return@launch done("USB access to the Nano's bootloader was declined")
                val jtag = NanoUsb.isUsbJtag(rom)
                val port = NanoUsb.open(usb, rom)
                try {
                    if (jtag) port.setLines(dtr = false, rts = false)          // RTS is the chip's reset on USB-Serial/JTAG
                    val res = EspRom(port) { note("nano: $it") }.flashSketch(img, jtag, port::setLines,
                        status = { m -> nanoMsg.value = m },
                        progress = { d, t -> nanoProgress.intValue = (d * 100L / t).toInt() })
                    done(if (res.resetOk) "Done: the new firmware is in slot app${res.slot} and the Nano is restarting on it. " +
                                          "Its WiFi comes up in about 20 s - Check the link to see its version."
                         else "Written and verified (slot app${res.slot}), but the Nano could not be restarted from here" +
                              (if (jtag) " - remove the B1 bridge" else "") + ", then tap its reset button or unplug it.")
                } finally { port.close() }
            } catch (e: Exception) {
                done("Not flashed: ${e.message ?: e.javaClass.simpleName}. The Nano keeps the firmware it had.")
            }
        }
    }

    // ---------------------------------------------------------------- updates

    private fun checkUpdates(quiet: Boolean = false) {
        Updater.setCustomUrl(this, updateUrl.value)
        if (!quiet) updateMsg.value = "Checking deckhub…"
        lifecycleScope.launch(Dispatchers.IO) {
            val result = runCatching { Updater.check(this@MainActivity) }
            withContext(Dispatchers.Main) {
                result.onSuccess { r ->
                    release.value = r
                    updateMsg.value = if (r == null) "You have the newest version" else "Version ${r.name} is available"
                }.onFailure { e -> if (!quiet) updateMsg.value = e.message ?: "update check failed" }
            }
        }
    }

    private fun installUpdate() {
        val r = release.value ?: return
        if (!Updater.canInstall(this)) {
            updateMsg.value = "Allow DeckD to install updates, then tap Install again"
            Updater.openInstallPermission(this); return
        }
        updateProgress.intValue = 0; updateMsg.value = "Downloading ${r.name}…"
        lifecycleScope.launch(Dispatchers.IO) {
            val result = runCatching {
                val apk = Updater.download(this@MainActivity, r) { p -> updateProgress.intValue = p }
                Updater.install(this@MainActivity, apk)
            }
            withContext(Dispatchers.Main) {
                updateProgress.intValue = -1
                updateMsg.value = result.fold({ "Installing ${r.name}…" }, { it.message ?: "update failed" })
            }
        }
    }

    // ---------------------------------------------------------------- UI

    @Composable
    private fun Screen() {
        LaunchedEffect(Unit) {
            while (true) {
                MirrorService.pump?.let { mirrorStatus.value = it.status; mirrorFps.floatValue = it.fps }
                if (mirroring.value && !MirrorService.running) mirroring.value = false
                SecondScreenService.instance?.let { s ->
                    secondStatus.value = s.error ?: s.pump.status
                    secondFps.floatValue = s.pump.fps
                    secondTitle.value = s.title.ifBlank { s.url }
                    s.pump.preview?.let { secondPreview.value = it.asImageBitmap() }
                }
                if (second.value && !SecondScreenService.running) second.value = false
                Updater.lastResult?.let { updateMsg.value = it; Updater.lastResult = null }
                val svc = netService(route.value)
                if (svc != null && connected.value != svc.isOpen && !linkBusy.value && !takingOver.value) {
                    connected.value = svc.isOpen
                    if (!svc.isOpen) {
                        setState(if (svc === Deckhub) "The gauge is back on deckhub's desktop" else "The gauge link let go - tap Connect to use it again")
                        stopMirror(); stopSecond()
                    }
                }
                vLock.value = Vehicle.lock
                val now = System.currentTimeMillis()                  // publish on deckhub and a connected display follows
                if (fwAuto.value && connected.value && !fwBusy.value && now - lastFwCheck > 15 * 60_000L) { lastFwCheck = now; checkFirmware(autoInstall = true) }
                delay(if (second.value) 200 else 500)
            }
        }
        MaterialTheme(colorScheme = darkColorScheme(primary = Accent, background = Bg, surface = Panel)) {
            Column(
                Modifier.fillMaxSize().background(Bg).verticalScroll(rememberScrollState()).padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp)
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Gauge Display", color = Accent, fontSize = 26.sp, fontWeight = FontWeight.Bold)
                    Spacer(Modifier.width(10.dp))
                    Text("v${BuildConfig.VERSION_NAME}", color = Dim, fontSize = 13.sp)
                }
                release.value?.let { UpdateBanner(it) }
                if (vLock.value && (mirroring.value || second.value)) DriveLockBanner()
                ConnectionCard()
                VehicleCard()
                SecondScreenCard()
                MirrorCard()
                SendCard()
                DisplayCard()
                FirmwareCard()
                if (route.value == Display.Route.LINK) LinkCard()
                NanoCard()
                TerminalCard()
                AppCard()
                Spacer(Modifier.height(24.dp))
            }
        }
    }

    @Composable
    private fun Section(title: String, content: @Composable () -> Unit) {
        Card(colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(14.dp), modifier = Modifier.fillMaxWidth()) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(title.uppercase(), color = Dim, fontSize = 12.sp, fontWeight = FontWeight.Bold, letterSpacing = 1.sp)
                content()
            }
        }
    }

    @Composable
    private fun Choice(label: String, selected: Boolean, enabled: Boolean = true, onClick: () -> Unit) {
        if (selected) Button(onClick = onClick, enabled = enabled) { Text(label) }
        else OutlinedButton(onClick = onClick, enabled = enabled) { Text(label) }
    }

    @Composable
    private fun UpdateBanner(r: Updater.Release) {
        Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF123A37)), shape = RoundedCornerShape(14.dp), modifier = Modifier.fillMaxWidth()) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("Update available: ${r.name}", color = Color.White, fontWeight = FontWeight.Bold)
                if (r.notes.isNotBlank()) Text(r.notes, color = Color(0xFFB8C4D0), fontSize = 13.sp)
                if (updateProgress.intValue >= 0) LinearProgressIndicator(progress = { updateProgress.intValue / 100f }, modifier = Modifier.fillMaxWidth())
                Button(onClick = { installUpdate() }, enabled = updateProgress.intValue < 0) { Text("Install ${r.name}") }
            }
        }
    }

    @OptIn(ExperimentalLayoutApi::class)
    @Composable
    private fun ConnectionCard() = Section("Display") {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(12.dp).clip(CircleShape).background(if (connected.value) Ok else Bad))
            Spacer(Modifier.width(10.dp))
            Text(state.value, color = Color.White, fontSize = 15.sp)
        }
        if (vitals.value.isNotEmpty()) Text(vitals.value, color = Dim, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            val free = !busyWithScreen && !linkBusy.value && !fwBusy.value
            Choice("USB cable", route.value == Display.Route.USB, enabled = free) { setRoute(Display.Route.USB) }
            Choice("Deckhub (WiFi)", route.value == Display.Route.DECKHUB, enabled = free) { setRoute(Display.Route.DECKHUB) }
            Choice("Gauge link (WiFi)", route.value == Display.Route.LINK, enabled = free) { setRoute(Display.Route.LINK) }
        }
        if (route.value == Display.Route.USB) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = { connect() }, enabled = !connected.value) { Text("Connect") }
                OutlinedButton(onClick = { refreshVitals() }, enabled = connected.value) { Text("Refresh") }
            }
        } else if (route.value == Display.Route.DECKHUB) {
            Text("The gauge is normally the Pi's second screen. Take it over to mirror this phone or run the second screen on it; " +
                 "release it and the Pi's desktop comes back.", color = Dim, fontSize = 13.sp)
            OutlinedTextField(value = deckhubToken.value, onValueChange = { deckhubToken.value = it.trim() }, label = { Text("Deck token") },
                              singleLine = true, modifier = Modifier.fillMaxWidth(),
                              visualTransformation = androidx.compose.ui.text.input.PasswordVisualTransformation(),
                              keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password))
            OutlinedTextField(value = deckhubHost.value, onValueChange = { deckhubHost.value = it.trim() }, label = { Text("Deckhub address (blank = deckhub)") },
                              singleLine = true, modifier = Modifier.fillMaxWidth(), keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri))
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (!connected.value) Button(onClick = { takeOver() }, enabled = !takingOver.value) { Text(if (takingOver.value) "Connecting…" else "Take over the gauge") }
                else Button(onClick = { releaseGauge() }, colors = ButtonDefaults.buttonColors(containerColor = Bad)) { Text("Release") }
                OutlinedButton(onClick = { refreshVitals() }, enabled = connected.value) { Text("Refresh") }
            }
        } else {
            Text("Straight to the gauge's own WiFi board - for the car, with no Pi. Put this phone's hotspot in the link's WIFI_NETWORKS, " +
                 "or join its Gauge-Link network (it starts that when it finds no hotspot within 20 s).", color = Dim, fontSize = 13.sp)
            OutlinedTextField(value = deckhubToken.value, onValueChange = { deckhubToken.value = it.trim() }, label = { Text("Deck token") },
                              singleLine = true, modifier = Modifier.fillMaxWidth(),
                              visualTransformation = androidx.compose.ui.text.input.PasswordVisualTransformation(),
                              keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password))
            OutlinedTextField(value = linkHost.value, onValueChange = { linkHost.value = it.trim() },
                              label = { Text("Link address (blank = gauge-link.local, 192.168.4.1)") },
                              singleLine = true, modifier = Modifier.fillMaxWidth(), keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri))
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (!connected.value) Button(onClick = { linkConnect() }, enabled = !takingOver.value && !linkBusy.value) { Text(if (takingOver.value) "Connecting…" else "Connect") }
                else Button(onClick = { releaseGauge() }, colors = ButtonDefaults.buttonColors(containerColor = Bad)) { Text("Release") }
                OutlinedButton(onClick = { if (connected.value) refreshVitals(); refreshLinkStatus() }, enabled = !linkBusy.value) { Text("Refresh") }
            }
            if (linkStatus.value.isNotBlank()) Text(linkStatus.value, color = Dim, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
        }
    }

    private fun netService(r: Display.Route): FrameService? = when (r) {
        Display.Route.DECKHUB -> Deckhub
        Display.Route.LINK -> LinkFrames
        Display.Route.USB -> null
    }

    private fun setRoute(r: Display.Route) {
        if (r == route.value) return
        if (route.value != Display.Route.USB) releaseGauge()
        route.value = r; Display.route = r
        getSharedPreferences("deckhub", 0).edit().putString("route", r.name).apply()
        connected.value = Display.isOpen; vitals.value = ""; displayFw.value = null; vehicleSetup(null, probe = false)
        when (r) {
            Display.Route.USB -> connect()
            Display.Route.DECKHUB -> setState("Take over the gauge from deckhub when you want it")
            Display.Route.LINK -> { setState("Connect to the gauge link when this phone is on its WiFi or hotspot"); refreshLinkStatus() }
        }
    }

    private fun takeOver() {
        getSharedPreferences("deckhub", 0).edit().putString("token", deckhubToken.value).putString("host", deckhubHost.value).apply()
        val hosts = if (deckhubHost.value.isNotBlank()) listOf(deckhubHost.value) else Deckhub.defaultHosts
        takingOver.value = true; setState("Asking deckhub for the gauge…")
        lifecycleScope.launch(Dispatchers.IO) {
            val err = Deckhub.connect(hosts, deckhubToken.value)
            withContext(Dispatchers.Main) {
                takingOver.value = false
                if (err != null) { connected.value = false; setState(err); return@withContext }
                connected.value = true; setState("The gauge is yours (through ${Deckhub.host})"); note("took over the gauge from deckhub")
                refreshVitals()
                readFirmware()
            }
        }
    }

    private fun releaseGauge() {
        stopMirror(); stopSecond()
        val svc = netService(route.value) ?: return
        lifecycleScope.launch(Dispatchers.IO) { svc.release() }
        connected.value = false; vitals.value = ""; vehicleSetup(null, probe = false)
        setState(if (svc === Deckhub) "Released - the gauge is back on deckhub's desktop" else "Released the gauge link"); note("released the gauge")
    }

    /** Takes the gauge link's frame service: the typed address, else gauge-link.local and 192.168.4.1, else whatever mDNS finds. */
    private fun linkConnect() {
        getSharedPreferences("deckhub", 0).edit().putString("token", deckhubToken.value).putString("link_host", linkHost.value).apply()
        val typed = linkHost.value.takeIf { it.isNotBlank() }
        val hosts = listOfNotNull(typed) + LinkFrames.defaultHosts.filter { it != typed }
        takingOver.value = true; setState("Connecting to the gauge link…")
        lifecycleScope.launch(Dispatchers.IO) {
            var err = LinkFrames.connect(hosts, deckhubToken.value, 3000)
            // on this phone's hotspot the link has an address nobody told us, and .local names do not resolve on every phone
            if (err != null && err.startsWith("could not reach")) {
                withContext(Dispatchers.Main) { setState("Looking for the gauge link on the network…") }
                GaugeLinkHttp.discover(this@MainActivity)?.let { found -> err = LinkFrames.connect(listOf(found), deckhubToken.value, 3000) }
            }
            withContext(Dispatchers.Main) {
                takingOver.value = false
                val e = err
                if (e != null) { connected.value = false; setState(e); return@withContext }
                linkHttpHost = LinkFrames.host
                connected.value = true
                setState("Connected to the gauge link at ${LinkFrames.host} (${LinkFrames.greeting?.removePrefix("OK")?.trim()})")
                note("connected to the gauge link")
                refreshVitals()
                readFirmware()
                refreshLinkStatus()
            }
        }
    }

    @OptIn(ExperimentalLayoutApi::class)
    @Composable
    private fun SecondScreenCard() = Section("Second screen") {
        Text("The display becomes its own screen running a web browser, so your phone stays free. Tap and drag on the picture " +
             "below to use it - the display has no touch of its own.", color = Dim, fontSize = 13.sp)
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedTextField(value = address.value, onValueChange = { address.value = it }, label = { Text("Web address or search") },
                              singleLine = true, modifier = Modifier.weight(1f),
                              keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Go),
                              keyboardActions = KeyboardActions(onGo = { if (address.value.isNotBlank()) go(address.value) }))
            Button(onClick = { if (address.value.isNotBlank()) go(address.value) }, enabled = connected.value) { Text("Go") }
        }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            listOf("Clock" to SecondScreenService.CLOCK_URL, "YouTube" to "https://m.youtube.com", "Google" to "https://www.google.com",
                   "Deck" to "http://pansie:8080").forEach { (label, u) ->
                OutlinedButton(onClick = { go(u) }, enabled = connected.value) { Text(label) }
            }
        }
        if (second.value) {
            Text("${secondStatus.value}  ·  ${"%.1f".format(secondFps.floatValue)} fps" + (if (secondTitle.value.isNotBlank()) "  ·  ${secondTitle.value.take(40)}" else ""),
                 fontSize = 13.sp, color = if (secondStatus.value == "live") Ok else Warn)
            Preview()
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                OutlinedButton(onClick = { SecondScreenService.instance?.back() }) { Text("Back") }
                OutlinedButton(onClick = { SecondScreenService.instance?.forward() }) { Text("Forward") }
                OutlinedButton(onClick = { SecondScreenService.instance?.reload() }) { Text("Reload") }
                OutlinedButton(onClick = { SecondScreenService.instance?.scroll(-300) }) { Text("Up") }
                OutlinedButton(onClick = { SecondScreenService.instance?.scroll(300) }) { Text("Down") }
            }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(value = typing.value, onValueChange = { typing.value = it }, label = { Text("Type into the page") },
                                  singleLine = true, modifier = Modifier.weight(1f),
                                  keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                                  keyboardActions = KeyboardActions(onSend = { SecondScreenService.instance?.let { it.type(typing.value); it.key(KeyEvent.KEYCODE_ENTER) }; typing.value = "" }))
                Button(onClick = { SecondScreenService.instance?.type(typing.value); typing.value = "" }) { Text("Type") }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = { SecondScreenService.instance?.key(KeyEvent.KEYCODE_ENTER) }) { Text("Enter") }
                OutlinedButton(onClick = { SecondScreenService.instance?.key(KeyEvent.KEYCODE_DEL) }) { Text("Backspace") }
            }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Text size: ${zoom.floatValue.toInt()}%", color = Color.White, modifier = Modifier.width(130.dp))
                Slider(value = zoom.floatValue, onValueChange = { zoom.floatValue = it }, valueRange = 70f..200f,
                       onValueChangeFinished = { SecondScreenService.instance?.zoom(zoom.floatValue.toInt()) }, modifier = Modifier.weight(1f))
            }
            Button(onClick = { stopSecond() }, colors = ButtonDefaults.buttonColors(containerColor = Bad)) { Text("Stop second screen") }
        } else {
            Button(onClick = { startSecond() }, enabled = connected.value) { Text("Start second screen") }
        }
    }

    /** The second screen as the display shows it. Taps and drags here are replayed on the display at the same spot. */
    @Composable
    private fun Preview() {
        val bmp = secondPreview.value
        Box(Modifier.fillMaxWidth().aspectRatio(Frames.W / Frames.H.toFloat()).clip(RoundedCornerShape(8.dp))
                .background(Color.Black).border(1.dp, Color(0xFF2A3442), RoundedCornerShape(8.dp))
                .pointerInput(Unit) {
                    awaitEachGesture {
                        fun map(o: Offset) = Offset(o.x / size.width * Frames.W, o.y / size.height * Frames.H)
                        val down = awaitFirstDown()
                        var last = map(down.position)
                        SecondScreenService.instance?.touch(MotionEvent.ACTION_DOWN, last.x, last.y)
                        down.consume()
                        while (true) {
                            val ev = awaitPointerEvent()
                            val c = ev.changes.firstOrNull() ?: break
                            last = map(c.position)
                            if (!c.pressed) break
                            SecondScreenService.instance?.touch(MotionEvent.ACTION_MOVE, last.x, last.y)
                            c.consume()
                        }
                        SecondScreenService.instance?.touch(MotionEvent.ACTION_UP, last.x, last.y)
                    }
                }) {
            if (bmp != null) Image(bitmap = bmp, contentDescription = "second screen", contentScale = ContentScale.FillBounds, modifier = Modifier.fillMaxSize())
            else Text("Starting…", color = Dim, modifier = Modifier.align(Alignment.Center))
        }
    }

    @OptIn(ExperimentalLayoutApi::class)
    @Composable
    private fun MirrorCard() = Section("Mirror this screen") {
        Text("Sends what is on your screen to the display, up to 8 frames a second (the display's limit). On Android 14 and later, " +
             "choose \"A single app\" in the prompt to show just one app.", color = Dim, fontSize = 13.sp)
        Text("Fit to the display", color = Color.White, fontSize = 14.sp)
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Frames.ScaleMode.entries.forEach { m ->
                Choice(m.label, scale.value == m) { scale.value = m; MirrorService.pump?.mode = m }
            }
        }
        Text(when (scale.value) {
            Frames.ScaleMode.FILL -> "Fills the whole display; the edges that don't fit are cropped."
            Frames.ScaleMode.FIT -> "Shows everything, with black bars where the shapes differ."
            Frames.ScaleMode.STRETCH -> "Fills the whole display by stretching the picture."
        }, color = Dim, fontSize = 12.sp)
        Row(verticalAlignment = Alignment.CenterVertically) {
            Switch(checked = rotate.value, onCheckedChange = { rotate.value = it; MirrorService.pump?.rotate = it })
            Spacer(Modifier.width(10.dp))
            Text("Turn sideways (a portrait phone fills more of the screen)", color = Color.White, fontSize = 14.sp)
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("Frames per second: ${fps.floatValue.toInt()}", color = Color.White, modifier = Modifier.width(170.dp))
            Slider(value = fps.floatValue, onValueChange = { fps.floatValue = it }, valueRange = 1f..GaugeLink.MAX_FPS.toFloat(),
                   steps = GaugeLink.MAX_FPS - 2, enabled = !mirroring.value, modifier = Modifier.weight(1f))
        }
        if (mirroring.value) {
            Text("${mirrorStatus.value}  ·  ${"%.1f".format(mirrorFps.floatValue)} fps", fontSize = 13.sp,
                 color = if (mirrorStatus.value == "live") Ok else Warn)
            Button(onClick = { stopMirror() }, colors = ButtonDefaults.buttonColors(containerColor = Bad)) { Text("Stop mirroring") }
        } else {
            Button(onClick = { askToMirror() }, enabled = connected.value) { Text("Start mirroring") }
        }
    }

    @Composable
    private fun SendCard() = Section("Send to the display") {
        Button(onClick = { photo.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageOnly)) },
               enabled = connected.value && !busyWithScreen) { Text("Choose a photo") }
        OutlinedTextField(value = cardText.value, onValueChange = { cardText.value = it }, label = { Text("Text card") },
                          modifier = Modifier.fillMaxWidth(), minLines = 2)
        Button(onClick = { val t = cardText.value; sendBitmap("text card") { Frames.textCard(t) } },
               enabled = connected.value && !busyWithScreen && cardText.value.isNotBlank()) { Text("Show text") }
    }

    @OptIn(ExperimentalLayoutApi::class)
    @Composable
    private fun DisplayCard() = Section("Display controls") {
        Text("The display's own pages", color = Dim, fontSize = 13.sp)
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            listOf("Dash" to 0, "Terminal" to 1, "Images" to 2, "Clock" to 3, "CAN" to 4, "Canvas" to 5, "About" to 7).forEach { (n, i) ->
                OutlinedButton(onClick = { sendCommand("j", "leave frame mode"); sendCommand("G$i", "page $n") },
                               enabled = connected.value && !busyWithScreen) { Text(n) }
            }
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("Backlight: ${backlight.floatValue.toInt()}", color = Color.White, modifier = Modifier.width(120.dp))
            Slider(value = backlight.floatValue, onValueChange = { backlight.floatValue = it }, valueRange = 0f..7f, steps = 6,
                   onValueChangeFinished = { sendCommand("b${backlight.floatValue.toInt()}", "backlight") }, enabled = connected.value,
                   modifier = Modifier.weight(1f))
        }
        if (backlight.floatValue > 4f) Text("High brightness can make the display drop off USB on phone power.", color = Warn, fontSize = 12.sp)
        Row(verticalAlignment = Alignment.CenterVertically) {
            Switch(checked = limitBrightness.value, onCheckedChange = { limitBrightness.value = it })
            Spacer(Modifier.width(10.dp))
            Text("Set a safe brightness when connecting", color = Color.White, fontSize = 14.sp)
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Switch(checked = notifyOn.value, onCheckedChange = { on ->
                notifyOn.value = on; NotifyForwarder.setEnabled(this@MainActivity, on)
                if (on && !NotifyForwarder.permitted(this@MainActivity)) startActivity(Intent(android.provider.Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
            })
            Spacer(Modifier.width(10.dp))
            Text("Show this phone's notifications in the display's status bar", color = Color.White, fontSize = 14.sp)
        }
        if (notifyOn.value && !notifyPermitted.value)
            Text("Allow notification access for DeckD in Android's settings, then come back.", color = Warn, fontSize = 12.sp)
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            OutlinedButton(onClick = { sendCommand("k" + SimpleDateFormat("yyyyMMddHHmmss", Locale.US).format(Date()), "set clock") }, enabled = connected.value) { Text("Set clock") }
            OutlinedButton(onClick = { sendCommand("S", "stats") }, enabled = connected.value) { Text("Link stats") }
            OutlinedButton(onClick = { sendCommand("x", "save settings") }, enabled = connected.value) { Text("Save settings") }
            OutlinedButton(onClick = { sendCommand("OHello from DeckD", "notice") }, enabled = connected.value) { Text("Test notice") }
        }
    }

    @OptIn(ExperimentalLayoutApi::class)
    @Composable
    private fun FirmwareCard() = Section("Display firmware") {
        val id = displayFw.value
        val idle = connected.value && !fwBusy.value && route.value == Display.Route.USB
        if (route.value == Display.Route.LINK) Text("Over WiFi the gauge link updates the display: see Gauge Link below. The buttons here need the USB cable.", color = Dim, fontSize = 13.sp)
        else if (route.value != Display.Route.USB) Text("Firmware updates need the display on this phone's USB (Connection: USB cable), or the gauge link.", color = Dim, fontSize = 13.sp)
        Text(when {
                 fwRebooting -> "Restarting…"
                 !connected.value -> "Connect the display to see which firmware it runs"
                 id != null -> "Running ${id.version} (build ${id.code}${if (id.built.isNotEmpty()) ", built ${id.built}" else ""})"
                 else -> "Running firmware older than 1.0 - it does not report a version"
             }, color = Color.White, fontSize = 15.sp)
        fwRelease.value?.let { r ->
            Text("On deckhub: ${r.name} (build ${r.code})" + if (r.notes.isNotBlank()) " - ${r.notes}" else "", color = Dim, fontSize = 13.sp)
        }
        if (fwMsg.value.isNotBlank()) Text(fwMsg.value, color = if (fwMsg.value.contains("DO NOT") || fwMsg.value.contains("J1")) Warn else Color.White, fontSize = 14.sp)
        if (fwProgress.intValue >= 0) LinearProgressIndicator(progress = { fwProgress.intValue / 100f }, modifier = Modifier.fillMaxWidth())
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            OutlinedButton(onClick = { checkFirmware() }, enabled = !fwBusy.value) { Text("Check deckhub") }
            val rel = fwRelease.value
            if (rel != null && rel.code > (id?.code ?: 0))
                Button(onClick = { installFirmware(rel) }, enabled = idle) { Text("Update to ${rel.name}") }
            OutlinedButton(onClick = { fwFile.launch(arrayOf("application/octet-stream", "*/*")) }, enabled = idle) { Text("Flash a file…") }
            fwSaved.value?.takeIf { fwSavedCode.intValue >= (id?.code ?: 0) }?.let { OutlinedButton(onClick = { flashSaved() }, enabled = idle) { Text("Re-flash saved $it") } }
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Switch(checked = fwAuto.value, onCheckedChange = { fwAuto.value = it; DisplayFirmware.setAutoUpdate(this@MainActivity, it) })
            Spacer(Modifier.width(10.dp))
            Text("Update the display automatically when a new version is published on deckhub", color = Color.White, fontSize = 14.sp)
        }
        Text("Unplugging while the file is being sent is safe: the display keeps its current firmware until all of it has arrived and " +
             "checked out. Keep it connected for the ~10 s of writing that follow - losing power then means recovering it with the J1 " +
             "cable. The last downloaded version stays on this phone, so you can re-flash without a network.", color = Dim, fontSize = 12.sp)
    }

    @Composable
    private fun DriveLockBanner() {
        Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF3A2E12)), shape = RoundedCornerShape(14.dp), modifier = Modifier.fillMaxWidth()) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(FramePump.PAUSED, color = Warn, fontWeight = FontWeight.Bold)
                Text("The display shows its gauges while the car moves. The picture comes back once it has stood still for a few seconds.",
                     color = Color(0xFFD8CCB0), fontSize = 13.sp)
            }
        }
    }

    @Composable
    private fun VehicleCard() = Section("Vehicle") {
        when {
            !connected.value -> Text("Connect the display to see the car's readings.", color = Dim, fontSize = 13.sp)
            vSupported.value == null -> Text("Asking the display what it can read…", color = Dim, fontSize = 13.sp)
            vSupported.value == false -> {
                Text("This display firmware has no vehicle support - update it (1.4 or newer).", color = Warn, fontSize = 14.sp)
                OutlinedButton(onClick = { readFirmware() }) { Text("Check again") }
            }
            else -> VehicleBody()
        }
    }

    @OptIn(ExperimentalLayoutApi::class)
    @Composable
    private fun VehicleBody() {
        val imperial = vImperial.value
        val values = vValues.value
        val obd = vObd.value
        Text(when (obd) {
                 null -> "No readings yet"
                 0 -> "OBD polling is off"
                 1 -> "Looking for the car's ECU…"
                 else -> "Reading the car"
             } + if (vLock.value) "  ·  drive lock holds" else "",
             color = if (obd == 2) Ok else Color.White, fontSize = 15.sp)
        if (vObdLine.value.isNotBlank()) Text(vObdLine.value, color = Dim, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
        if (vMsg.value.isNotBlank()) Text(vMsg.value, color = Warn, fontSize = 13.sp)
        val known = vChannels.associateBy { it.key }
        val keys = vChannels.map { it.key }.filter { it in values } + values.keys.filter { it !in known }
        if (keys.isEmpty()) {
            Text(if (obd == 0) "Turn OBD on to read the standard channels (ignition on or engine running)."
                 else "No channel has a reading yet - is the ignition on and the OBD cable in?", color = Dim, fontSize = 13.sp)
        } else {
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                keys.forEach { k -> Tile(known[k], k, values[k] ?: 0.0, imperial) }
            }
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Switch(checked = obd != null && obd != 0, onCheckedChange = { setObd(it) })
            Spacer(Modifier.width(10.dp))
            Text("Read the car over OBD-II (off: only listen to the bus)", color = Color.White, fontSize = 14.sp)
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Switch(checked = imperial, onCheckedChange = { setImperial(it) })
            Spacer(Modifier.width(10.dp))
            Text("Imperial units (mph, °F, psi), here and on the gauge page", color = Color.White, fontSize = 14.sp)
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Switch(checked = vLockOn.value, onCheckedChange = { setDriveLock(it) })
            Spacer(Modifier.width(10.dp))
            Text("Drive lock: only gauges on the display while the car moves", color = Color.White, fontSize = 14.sp)
        }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Button(onClick = { sendCommand("j", "leave frame mode"); sendCommand("G8", "gauges page") }, enabled = !busyWithScreen) { Text("Show gauges on the display") }
            OutlinedButton(onClick = { loadChannels() }) { Text("Reload channels") }
        }
        if (vChannels.isNotEmpty()) {
            Text("The six gauges on the display's gauge page", color = Dim, fontSize = 13.sp)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                for (i in 0 until 6) GaugeSlot(i)
            }
            OutlinedButton(onClick = { applyGauges() }, enabled = vGauges.size >= 6) { Text("Put these on the gauge page") }
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Switch(checked = vShowSignals.value, onCheckedChange = { vShowSignals.value = it })
            Spacer(Modifier.width(10.dp))
            Text("Custom CAN signals", color = Color.White, fontSize = 14.sp)
        }
        if (vShowSignals.value) Signals()
    }

    @Composable
    private fun Tile(ch: VehicleData.Channel?, key: String, raw: Double, imperial: Boolean) {
        val unit = ch?.unit ?: ""
        val (v, u) = VehicleData.convert(raw, unit, imperial)
        val lo = ch?.let { VehicleData.convert(it.min, unit, imperial).first }
        val hi = ch?.let { VehicleData.convert(it.max, unit, imperial).first }
        Column(Modifier.fillMaxWidth(0.48f).background(Bg, RoundedCornerShape(10.dp)).padding(10.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(ch?.label ?: key, color = Dim, fontSize = 12.sp, maxLines = 1)
            Row(verticalAlignment = Alignment.Bottom) {
                Text(VehicleData.format(v), color = Color.White, fontSize = 22.sp, fontWeight = FontWeight.Bold, fontFamily = FontFamily.Monospace)
                Spacer(Modifier.width(4.dp))
                Text(u, color = Dim, fontSize = 12.sp)
            }
            if (lo != null && hi != null && hi > lo)
                LinearProgressIndicator(progress = { ((v - lo) / (hi - lo)).toFloat().coerceIn(0f, 1f) }, modifier = Modifier.fillMaxWidth())
        }
    }

    @Composable
    private fun GaugeSlot(i: Int) {
        val open = remember { mutableStateOf(false) }
        Box {
            OutlinedButton(onClick = { open.value = true }) { Text("${i + 1}: ${vGauges.getOrNull(i) ?: "-"}") }
            DropdownMenu(expanded = open.value, onDismissRequest = { open.value = false }) {
                vChannels.forEach { ch ->
                    DropdownMenuItem(text = { Text("${ch.key} - ${ch.label}") }, onClick = {
                        open.value = false
                        while (vGauges.size <= i) vGauges.add(ch.key)
                        vGauges[i] = ch.key
                    })
                }
            }
        }
    }

    @Composable
    private fun Field(label: String, value: String, modifier: Modifier, number: Boolean = false, onChange: (String) -> Unit) =
        OutlinedTextField(value = value, onValueChange = onChange, label = { Text(label) }, singleLine = true, modifier = modifier,
                          keyboardOptions = KeyboardOptions(keyboardType = if (number) KeyboardType.Decimal else KeyboardType.Text))

    @OptIn(ExperimentalLayoutApi::class)
    @Composable
    private fun Signals() {
        val customs = vChannels.filter { it.src == "sig" }
        if (customs.isEmpty()) Text("No custom signals yet.", color = Dim, fontSize = 13.sp)
        customs.forEach { ch ->
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("${ch.key}  ${ch.label} (${ch.unit}, ${VehicleData.format(ch.min)}..${VehicleData.format(ch.max)})", color = Color.White,
                     fontSize = 14.sp, modifier = Modifier.weight(1f))
                OutlinedButton(onClick = { removeSignal(ch.key) }) { Text("Remove") }
            }
        }
        Text("Decoded from the car's own broadcast frames: value = raw × scale + offset. Intel (le): start is the lowest bit; " +
             "Motorola (be, as in DBC files): the highest. Bits are numbered byte × 8 + bit.", color = Dim, fontSize = 12.sp)
        val v = sig.value
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Field("Key", v.key, Modifier.weight(1f)) { sig.value = v.copy(key = it.lowercase().trim()) }
            Field("CAN id (hex)", v.id, Modifier.weight(1f)) { sig.value = v.copy(id = it.trim()) }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Field("Start bit", v.start, Modifier.weight(1f), number = true) { sig.value = v.copy(start = it.trim()) }
            Field("Length (bits)", v.len, Modifier.weight(1f), number = true) { sig.value = v.copy(len = it.trim()) }
        }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Choice("Intel (le)", !v.bigEndian) { sig.value = v.copy(bigEndian = false) }
            Choice("Motorola (be)", v.bigEndian) { sig.value = v.copy(bigEndian = true) }
            Choice("Unsigned", !v.signed) { sig.value = v.copy(signed = false) }
            Choice("Signed", v.signed) { sig.value = v.copy(signed = true) }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Field("Scale", v.scale, Modifier.weight(1f), number = true) { sig.value = v.copy(scale = it.trim()) }
            Field("Offset", v.offset, Modifier.weight(1f), number = true) { sig.value = v.copy(offset = it.trim()) }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Field("Unit", v.unit, Modifier.weight(1f)) { sig.value = v.copy(unit = it.trim()) }
            Field("Min", v.min, Modifier.weight(1f), number = true) { sig.value = v.copy(min = it.trim()) }
            Field("Max", v.max, Modifier.weight(1f), number = true) { sig.value = v.copy(max = it.trim()) }
        }
        Field("Label", v.label, Modifier.fillMaxWidth()) { sig.value = v.copy(label = it) }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Button(onClick = { addSignal() }) { Text("Add signal") }
            OutlinedButton(onClick = { sendCommand("Cw", "save signals") }) { Text("Save to the microSD") }
        }
        Text("Added signals work straight away; Save keeps them on the display's microSD for the next start.", color = Dim, fontSize = 12.sp)
    }

    @OptIn(ExperimentalLayoutApi::class)
    @Composable
    private fun LinkCard() = Section("Gauge link") {
        val idle = !linkBusy.value && !fwBusy.value
        if (linkStatus.value.isNotBlank()) Text(linkStatus.value, color = Dim, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
        OutlinedButton(onClick = { refreshLinkStatus() }, enabled = !linkBusy.value) { Text("Check the link") }

        Text("Display firmware over WiFi", color = Color.White, fontSize = 15.sp, fontWeight = FontWeight.Bold)
        Text("The link takes the whole file and checks it before the display is touched; the display keeps its current firmware " +
             "until the new one has arrived and checked out.", color = Dim, fontSize = 12.sp)
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            OutlinedButton(onClick = { linkFwFile.launch(arrayOf("application/octet-stream", "*/*")) }, enabled = idle) { Text("Pick a .bin…") }
            fwSaved.value?.let { OutlinedButton(onClick = { linkLoadSaved() }, enabled = idle) { Text("Saved $it") } }
            val rel = fwRelease.value
            if (rel != null) OutlinedButton(onClick = { linkLoadDeckhub(rel) }, enabled = idle) { Text("Deckhub ${rel.name}") }
            else OutlinedButton(onClick = { checkFirmware() }, enabled = idle) { Text("Check deckhub") }
        }
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedTextField(value = linkUrl.value, onValueChange = { linkUrl.value = it }, label = { Text("Or download from (e.g. http://my-pc:8000/fw.bin)") },
                              singleLine = true, modifier = Modifier.weight(1f),
                              keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Go),
                              keyboardActions = KeyboardActions(onGo = { if (linkUrl.value.isNotBlank() && idle) linkLoadUrl() }))
            Button(onClick = { linkLoadUrl() }, enabled = idle && linkUrl.value.isNotBlank()) { Text("Get") }
        }
        linkImg.value?.let {
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Button(onClick = { linkFlash(bootloader = false) }, enabled = idle) { Text("Send to the display") }
                OutlinedButton(onClick = { linkFlash(bootloader = true) }, enabled = idle) { Text("Write through the bootloader") }
            }
            Text("The bootloader route is for a display that cannot update itself: a dark screen, or firmware from before 1.0.", color = Dim, fontSize = 12.sp)
        }
        if (linkMsg.value.isNotBlank()) Text(linkMsg.value, color = if (linkMsg.value.contains("DO NOT")) Warn else Color.White, fontSize = 14.sp)
        if (linkJob.value.isNotBlank()) Text(linkJob.value, color = Dim, fontSize = 13.sp, fontFamily = FontFamily.Monospace)
        if (linkProgress.intValue >= 0) LinearProgressIndicator(progress = { linkProgress.intValue / 100f }, modifier = Modifier.fillMaxWidth())
        Text("While the display is being programmed (up to a couple of minutes) keep the gauge powered: do not switch the ignition " +
             "off or unplug it. If it is interrupted anyway, Recover writes back the last firmware the link saw running.", color = Warn, fontSize = 12.sp)
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            OutlinedButton(onClick = { linkRun("/display/recover", "Writing back the known-good firmware") }, enabled = idle) { Text("Recover") }
            OutlinedButton(onClick = { linkRun("/display/reset", "Resetting the display") }, enabled = idle) { Text("Reset the display") }
        }

        Text("The link's own firmware", color = Color.White, fontSize = 15.sp, fontWeight = FontWeight.Bold)
        Text("Pick gauge_link.ino.bin from the sketch's build. The link installs it beside the running one and restarts on it; " +
             "an upload that breaks off changes nothing.", color = Dim, fontSize = 12.sp)
        OutlinedButton(onClick = { linkSelfFile.launch(arrayOf("application/octet-stream", "*/*")) }, enabled = idle) { Text("Update the link…") }
        if (linkSelfMsg.value.isNotBlank()) Text(linkSelfMsg.value, color = Color.White, fontSize = 14.sp)
    }

    @OptIn(ExperimentalLayoutApi::class)
    @Composable
    private fun NanoCard() = Section("Gauge link over USB") {
        Text("Flash the Arduino Nano ESP32 inside the gauge straight from this phone: plug the Nano's own USB-C into the phone with an " +
             "OTG cable. The app restarts it into the ESP32-S3's ROM bootloader, writes the new sketch into the slot that is not running, " +
             "checks it, and only then switches over - so an unplug half-way leaves the old firmware booting. No WiFi, token or PC needed.",
             color = Dim, fontSize = 12.sp)
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            OutlinedButton(onClick = { nanoFile.launch(arrayOf("application/octet-stream", "*/*")) }, enabled = !nanoBusy.value) { Text("Pick gauge_link.ino.bin…") }
        }
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedTextField(value = nanoUrl.value, onValueChange = { nanoUrl.value = it }, label = { Text("Or download from (http://…/gauge_link.ino.bin)") },
                              singleLine = true, modifier = Modifier.weight(1f),
                              keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Go),
                              keyboardActions = KeyboardActions(onGo = { if (!nanoBusy.value) nanoLoadUrl() }))
            Button(onClick = { nanoLoadUrl() }, enabled = !nanoBusy.value && nanoUrl.value.isNotBlank()) { Text("Get") }
        }
        nanoImgName.value?.let { Text("Firmware: $it", color = Color.White, fontSize = 13.sp) }
        Button(onClick = { nanoFlash() }, enabled = !nanoBusy.value && nanoImgName.value != null) { Text("Flash the Nano") }
        if (nanoMsg.value.isNotBlank()) Text(nanoMsg.value, color = Color.White, fontSize = 14.sp)
        if (nanoProgress.intValue >= 0) LinearProgressIndicator(progress = { nanoProgress.intValue / 100f }, modifier = Modifier.fillMaxWidth())
        Text("A Nano whose sketch no longer starts: bridge the B1 pad to GND, tap its reset button, remove the bridge, then Flash. " +
             "Writing takes about half a minute.", color = Dim, fontSize = 12.sp)
    }

    @Composable
    private fun TerminalCard() = Section("Terminal") {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedTextField(value = command.value, onValueChange = { command.value = it }, label = { Text("Command (? lists them)") },
                              singleLine = true, modifier = Modifier.weight(1f),
                              keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                              keyboardActions = KeyboardActions(onSend = { if (command.value.isNotBlank()) sendCommand(command.value.trim()) }))
            Button(onClick = { if (command.value.isNotBlank()) sendCommand(command.value.trim()) }, enabled = connected.value) { Text("Send") }
        }
        Column(Modifier.fillMaxWidth().background(Bg, RoundedCornerShape(8.dp)).padding(10.dp)) {
            if (log.isEmpty()) Text("Replies from the display appear here.", color = Dim, fontSize = 12.sp)
            log.take(20).forEach { Text(it, color = Color(0xFFB8C4D0), fontSize = 12.sp, fontFamily = FontFamily.Monospace) }
        }
    }

    @Composable
    private fun AppCard() = Section("App") {
        Text("DeckD ${BuildConfig.VERSION_NAME} (build ${BuildConfig.VERSION_CODE}). Updates come from deckhub over Tailscale - " +
             "keep the Tailscale app connected to check.", color = Dim, fontSize = 13.sp)
        if (updateMsg.value.isNotBlank()) Text(updateMsg.value, color = Color.White, fontSize = 14.sp)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = { checkUpdates() }) { Text("Check for updates") }
            if (release.value != null) OutlinedButton(onClick = { installUpdate() }, enabled = updateProgress.intValue < 0) { Text("Install") }
        }
        OutlinedTextField(value = updateUrl.value, onValueChange = { updateUrl.value = it },
                          label = { Text("Update address (blank = deckhub)") }, singleLine = true, modifier = Modifier.fillMaxWidth(),
                          keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Done),
                          keyboardActions = KeyboardActions(onDone = { Updater.setCustomUrl(this@MainActivity, updateUrl.value) }))
    }
}
