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
import androidx.lifecycle.lifecycleScope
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

    // route: this phone's USB, or the gauge on deckhub (the Pi) over WiFi
    private val route = mutableStateOf(Display.Route.USB)
    private val deckhubToken = mutableStateOf("")
    private val deckhubHost = mutableStateOf("")
    private val takingOver = mutableStateOf(false)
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
            route.value = if (p.getString("route", "USB") == "DECKHUB") Display.Route.DECKHUB else Display.Route.USB
            Display.route = route.value
        }
        fwAuto.value = DisplayFirmware.autoUpdate(this)
        notifyOn.value = NotifyForwarder.enabled(this)
        DisplayFirmware.cached(this)?.first?.let { fwSaved.value = it.name; fwSavedCode.intValue = it.code }
        setContent { Screen() }
        connect()
        if (System.currentTimeMillis() - Updater.lastCheck(this) > 6 * 3600_000L) checkUpdates(quiet = true)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        if (intent.action == UsbManager.ACTION_USB_DEVICE_ATTACHED) connect()   // plugged in while the app was open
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
        if (route.value == Display.Route.DECKHUB) return            // deckhub is taken over on purpose, with its own button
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
            val id = GaugeLink.identify()
            withContext(Dispatchers.Main) {
                displayFw.value = id
                if (fwRebooting) {
                    fwRebooting = false; fwBusy.value = false
                    val want = fwExpect; fwExpect = null
                    fwMsg.value = when {
                        id == null -> "The display restarted but does not report a version - it is running firmware older than 1.0"
                        want != null && id.code != want -> "The display restarted on ${id.version} (build ${id.code}), not build $want - the update did not take. Its previous firmware is intact."
                        else -> "Display updated: now running firmware ${id.version} (build ${id.code})"
                    }
                    note(fwMsg.value)
                } else if (fwAuto.value && !fwBusy.value) checkFirmware(autoInstall = true)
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
                    if (autoInstall && newer && GaugeLink.isOpen && !fwBusy.value) {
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
                if (route.value == Display.Route.DECKHUB && connected.value != Deckhub.isOpen) {
                    connected.value = Deckhub.isOpen
                    if (!Deckhub.isOpen) { setState("The gauge is back on deckhub's desktop"); stopMirror(); stopSecond() }
                }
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
                ConnectionCard()
                SecondScreenCard()
                MirrorCard()
                SendCard()
                DisplayCard()
                FirmwareCard()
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

    @Composable
    private fun ConnectionCard() = Section("Display") {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(12.dp).clip(CircleShape).background(if (connected.value) Ok else Bad))
            Spacer(Modifier.width(10.dp))
            Text(state.value, color = Color.White, fontSize = 15.sp)
        }
        if (vitals.value.isNotEmpty()) Text(vitals.value, color = Dim, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Choice("USB cable", route.value == Display.Route.USB, enabled = !busyWithScreen) { setRoute(Display.Route.USB) }
            Choice("Deckhub (WiFi)", route.value == Display.Route.DECKHUB, enabled = !busyWithScreen) { setRoute(Display.Route.DECKHUB) }
        }
        if (route.value == Display.Route.USB) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = { connect() }, enabled = !connected.value) { Text("Connect") }
                OutlinedButton(onClick = { refreshVitals() }, enabled = connected.value) { Text("Refresh") }
            }
        } else {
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
        }
    }

    private fun setRoute(r: Display.Route) {
        if (r == route.value) return
        if (route.value == Display.Route.DECKHUB) releaseGauge()
        route.value = r; Display.route = r
        getSharedPreferences("deckhub", 0).edit().putString("route", r.name).apply()
        connected.value = Display.isOpen; vitals.value = ""
        if (r == Display.Route.USB) connect() else setState("Take over the gauge from deckhub when you want it")
    }

    private fun takeOver() {
        getSharedPreferences("deckhub", 0).edit().putString("token", deckhubToken.value).putString("host", deckhubHost.value).apply()
        val hosts = if (deckhubHost.value.isNotBlank()) listOf(deckhubHost.value) else Deckhub.DEFAULT_HOSTS
        takingOver.value = true; setState("Asking deckhub for the gauge…")
        lifecycleScope.launch(Dispatchers.IO) {
            val err = Deckhub.connect(hosts, deckhubToken.value)
            withContext(Dispatchers.Main) {
                takingOver.value = false
                if (err != null) { connected.value = false; setState(err); return@withContext }
                connected.value = true; setState("The gauge is yours (through ${Deckhub.host})"); note("took over the gauge from deckhub")
                refreshVitals()
            }
        }
    }

    private fun releaseGauge() {
        stopMirror(); stopSecond()
        lifecycleScope.launch(Dispatchers.IO) { Deckhub.release() }
        connected.value = false; vitals.value = ""; setState("Released - the gauge is back on deckhub's desktop"); note("released the gauge")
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
        if (route.value != Display.Route.USB) Text("Firmware updates need the display on this phone's USB (Connection: USB cable).", color = Dim, fontSize = 13.sp)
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
