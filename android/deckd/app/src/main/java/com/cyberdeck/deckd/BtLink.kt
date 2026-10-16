package com.cyberdeck.deckd

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothSocket
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.wifi.WifiNetworkSpecifier
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.OutputStream
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/**
 * The Bluetooth link to the deck (pi/cyberdeck/btlink.py), the way Android Auto starts: a classic Bluetooth serial channel
 * (RFCOMM, SPP) to the paired Pi that needs no network, carries the deck's state, radar alerts and the phone's sensors, answers
 * small HTTP requests on the deck's behalf, and tells this app where the Pi is on WiFi for the big things (the globe, the
 * camera). When the Pi reports its own WiFi (DeckNet) is up and the deck is not reachable any other way, the app joins
 * DeckNet for deck traffic only - the phone keeps mobile data for everything else.
 *
 * Pairing is done once in Android's Bluetooth settings (the deck appears under its hostname); the deck accepts without a PIN.
 */
object BtLink {
    val SPP: UUID = UUID.fromString("00001101-0000-1000-8000-00805f9b34fb")
    @Volatile var connected = false
    @Volatile var deviceName = ""
    @Volatile var hello: JSONObject? = null
    @Volatile var lastState: JSONObject? = null
    @Volatile var lastStateAt = 0L
    @Volatile var deckNetwork: Network? = null        // the DeckNet WiFi, when joined through a network request
    @Volatile var status = "off"
    @Volatile var connectStatus = ""            // the hand-off's own line: "sharing <ssid>", "asking the deck for DeckNet", "on DeckNet", ...
    @Volatile var deckWindowOpen = false
    @Volatile var service: BtLinkService? = null
    internal var out: OutputStream? = null
    internal val pending = ConcurrentHashMap<Int, Pair<CountDownLatch, Array<JSONObject?>>>()
    private val ids = AtomicInteger(1)

    fun hasPermission(ctx: Context) = Build.VERSION.SDK_INT < 31 || ctx.checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) == PackageManager.PERMISSION_GRANTED

    @Synchronized fun send(obj: JSONObject): Boolean = try { out?.let { it.write((obj.toString() + "\n").toByteArray()); it.flush(); true } ?: false } catch (e: Exception) { false }

    fun sendSensors(body: JSONObject): Boolean { body.put("t", "sensors"); return send(body) }

    fun requestNet(want: String): Boolean = send(JSONObject().put("t", "net").put("want", want))

    /** The Connect hand-off, run off the main thread by the service. */
    fun connect(ctx: Context) { service?.connectDeck() ?: run { startIfAllowed(ctx); connectStatus = "starting the Bluetooth link" } }

    fun release() { service?.releaseDeckNet("asked") }

    /** An HTTP request carried over Bluetooth to the cyberdeck app on the Pi; null when the link is down or it timed out. */
    fun http(method: String, path: String, body: JSONObject?, timeoutMs: Long = 6000): DeckApi.Reply? {
        if (!connected) return null
        val id = ids.getAndIncrement(); val latch = CountDownLatch(1); val box = arrayOfNulls<JSONObject>(1)
        pending[id] = latch to box
        val req = JSONObject().put("t", "http").put("id", id).put("m", method).put("p", path); if (body != null) req.put("body", body)
        if (!send(req)) { pending.remove(id); return null }
        latch.await(timeoutMs, TimeUnit.MILLISECONDS); pending.remove(id)
        val r = box[0] ?: return null
        return DeckApi.Reply(r.optInt("code", 503), r.optString("body", ""))
    }

    /** Addresses the Pi reported, best first: DeckNet's when joined, else what it has on WiFi. */
    fun hosts(): List<String> {
        val h = hello ?: return emptyList(); val out = ArrayList<String>()
        if (deckNetwork != null) h.optJSONObject("decknet")?.optString("ip")?.takeIf { it.isNotBlank() }?.let { out.add(it) }
        val ips = h.optJSONArray("ips"); if (ips != null) for (i in 0 until ips.length()) ips.optString(i).takeIf { it.isNotBlank() && it !in out }?.let { out.add(it) }
        return out
    }

    fun startIfAllowed(ctx: Context) {
        if (!hasPermission(ctx) || !ctx.getSharedPreferences("deckhub", 0).getBoolean("bt_link", true)) return
        ctx.startForegroundService(Intent(ctx, BtLinkService::class.java))
    }

    fun stop(ctx: Context) = ctx.stopService(Intent(ctx, BtLinkService::class.java))

    /** The bonded device that is the deck: the one picked in settings, else a bonded name that looks like the deck. */
    fun deckDevice(ctx: Context): BluetoothDevice? {
        val adapter = ctx.getSystemService(BluetoothManager::class.java)?.adapter ?: return null
        if (!hasPermission(ctx)) return null
        val bonded = runCatching { adapter.bondedDevices }.getOrNull() ?: return null
        val wanted = ctx.getSharedPreferences("deckhub", 0).getString("bt_device", "").orEmpty()
        bonded.firstOrNull { it.address == wanted }?.let { return it }
        return bonded.firstOrNull { d -> val n = (runCatching { d.name }.getOrNull() ?: "").lowercase(); n.contains("deckhub") || n.contains("cyberdeck") || n.contains("deck") }
    }
}

class BtLinkService : Service() {
    @Volatile private var running = false
    private var thread: Thread? = null
    private var socket: BluetoothSocket? = null
    private var lastAlert = ""
    private var netCallback: ConnectivityManager.NetworkCallback? = null
    @Volatile private var handoff: Thread? = null
    private var releaseTimer: Thread? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CH, "Bluetooth link to the deck", NotificationManager.IMPORTANCE_LOW))
        nm.createNotificationChannel(NotificationChannel(PhoneSensorsService.CH_ALERT, "Radar alerts", NotificationManager.IMPORTANCE_HIGH).apply { enableVibration(true) })
        val n = note("looking for the deck")
        if (Build.VERSION.SDK_INT >= 29) startForeground(NOTE_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE) else startForeground(NOTE_ID, n)
        running = true; BtLink.service = this
        thread = Thread({ loop() }, "btlink").apply { isDaemon = true; start() }
    }

    /**
     * The hand-off the phone drives, like Android Auto: if the deck already answers over a WiFi both share (the hotspot, home),
     * hold that; else ask the Pi over Bluetooth to raise DeckNet, wait for it, and join it for deck traffic only. Android asks
     * once whether this app may connect to DeckNet; after that it is automatic.
     */
    fun connectDeck() {
        if (handoff?.isAlive == true) return
        handoff = Thread({
            try {
                BtLink.connectStatus = "checking the deck over WiFi"
                if (reachable(3000)) { BtLink.connectStatus = "sharing " + (BtLink.hello?.optJSONObject("wifi")?.optString("ssid")?.ifBlank { null } ?: "a WiFi network") + " with the deck"; return@Thread }
                if (!BtLink.connected) { BtLink.connectStatus = "no Bluetooth link to the deck yet"; return@Thread }
                val dn = BtLink.hello?.optJSONObject("decknet")
                if (dn != null && !dn.optBoolean("installed", true)) { BtLink.connectStatus = "DeckNet is not installed on the Pi (deck-net install.sh)"; return@Thread }
                BtLink.connectStatus = "asking the deck for DeckNet"; BtLink.requestNet("decknet")
                val t0 = System.currentTimeMillis()
                while (System.currentTimeMillis() - t0 < 40000 && BtLink.hello?.optJSONObject("decknet")?.optBoolean("up") != true) { if (System.currentTimeMillis() - t0 > 8000) BtLink.requestNet("decknet"); sleep(1000) }
                val up = BtLink.hello?.optJSONObject("decknet")
                if (up?.optBoolean("up") != true) { BtLink.connectStatus = "the deck did not bring DeckNet up"; return@Thread }
                BtLink.connectStatus = "joining DeckNet"; joinDeckNet(up.optString("ssid", "DeckNet"), up.optString("psk", ""))
            } catch (e: Exception) { BtLink.connectStatus = "hand-off failed: ${e.message?.take(60)}" }
        }, "deck-handoff").apply { isDaemon = true; start() }
    }

    private fun reachable(timeoutMs: Int): Boolean = runCatching { DeckApi.get(this, "/state", timeoutMs).code == 200 }.getOrDefault(false)

    private fun joinDeckNet(ssid: String, psk: String) {
        if (Build.VERSION.SDK_INT < 29 || psk.isBlank()) { BtLink.connectStatus = "cannot join DeckNet on this Android"; return }
        val cm = getSystemService(ConnectivityManager::class.java)
        netCallback?.let { runCatching { cm.unregisterNetworkCallback(it) } }
        val spec = WifiNetworkSpecifier.Builder().setSsid(ssid).setWpa2Passphrase(psk).build()
        val req = NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI).removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET).setNetworkSpecifier(spec).build()
        val cb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) { BtLink.deckNetwork = network; BtLink.connectStatus = "on DeckNet with the deck"; setStatus("on DeckNet for the deck's data") }
            override fun onLost(network: Network) { if (BtLink.deckNetwork == network) { BtLink.deckNetwork = null; BtLink.connectStatus = "DeckNet dropped" } }
            override fun onUnavailable() { netCallback = null; BtLink.connectStatus = "DeckNet refused or not in range (Android may be holding WiFi for Android Auto)" }
        }
        netCallback = cb
        runCatching { cm.requestNetwork(req, cb, 30000) }.onFailure { netCallback = null; BtLink.connectStatus = "DeckNet request failed: ${it.message?.take(50)}" }
    }

    /** Leaving: drop the DeckNet request and tell the Pi to go back to looking for known networks. */
    fun releaseDeckNet(why: String) {
        netCallback?.let { runCatching { getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(it) } }
        netCallback = null; BtLink.deckNetwork = null
        if (BtLink.connected) BtLink.requestNet("auto")
        BtLink.connectStatus = "released ($why)"
    }

    /** The deck window closed: release after a grace period unless it comes back (switching screens must not flap the WiFi). */
    fun windowClosed() {
        releaseTimer?.interrupt()
        releaseTimer = Thread({ try { Thread.sleep(20000); if (!BtLink.deckWindowOpen && netCallback != null) releaseDeckNet("deck window closed") } catch (_: InterruptedException) {} }, "deck-release").apply { isDaemon = true; start() }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) { stopSelf(); return START_NOT_STICKY }
        return START_STICKY
    }

    private fun loop() {
        var backoff = 3000L
        while (running) {
            val dev = BtLink.deckDevice(this)
            if (dev == null) { setStatus("no paired deck - pair it in Bluetooth settings"); sleep(10000); continue }
            BtLink.deviceName = runCatching { dev.name }.getOrNull() ?: dev.address
            setStatus("connecting to ${BtLink.deviceName}")
            val adapter = getSystemService(BluetoothManager::class.java)?.adapter
            try {
                runCatching { adapter?.cancelDiscovery() }
                val s = dev.createRfcommSocketToServiceRecord(BtLink.SPP); socket = s; s.connect()
                BtLink.out = s.outputStream; BtLink.connected = true; backoff = 3000L
                setStatus("linked to ${BtLink.deviceName}")
                BtLink.send(JSONObject().put("t", "hello"))
                val reader = BufferedReader(InputStreamReader(s.inputStream))
                while (running) { val line = reader.readLine() ?: break; if (line.isNotBlank()) handle(line) }
            } catch (e: Exception) {
                setStatus("link down: ${e.message?.take(60) ?: e.javaClass.simpleName}")
            } finally {
                BtLink.connected = false; BtLink.out = null; runCatching { socket?.close() }; socket = null
            }
            if (running) { sleep(backoff); backoff = (backoff * 2).coerceAtMost(30000L) }
        }
    }

    private fun handle(line: String) {
        val m = runCatching { JSONObject(line) }.getOrNull() ?: return
        when (m.optString("t")) {
            "hello" -> { BtLink.hello = m; setStatus("linked to ${BtLink.deviceName} · deck at " + (BtLink.hosts().firstOrNull() ?: "no WiFi")) }
            "net" -> BtLink.connectStatus = if (m.optBoolean("ok")) "deck accepted: ${m.optString("want")}" else "the deck could not take the DeckNet request"
            "state" -> { BtLink.lastState = m; BtLink.lastStateAt = System.currentTimeMillis(); alerts(m) }
            "http" -> BtLink.pending[m.optInt("id")]?.let { (latch, box) -> box[0] = m; latch.countDown() }
            "pong" -> {}
        }
    }

    /** Radar alerts over Bluetooth, when the phone sensors service is not already doing it over HTTP. */
    private fun alerts(m: JSONObject) {
        if (PhoneSensorsService.running) return
        val radar = m.optJSONObject("radar") ?: return
        val alert = radar.optString("alert", ""); if (alert == lastAlert) return
        val nm = getSystemService(NotificationManager::class.java)
        if (alert.isNotBlank()) nm.notify(PhoneSensorsService.ALERT_ID, NotificationCompat.Builder(this, PhoneSensorsService.CH_ALERT)
            .setSmallIcon(android.R.drawable.ic_dialog_alert).setContentTitle("Rad: $alert").setContentText("${radar.optString("band").ifBlank { "untuned" }}  ${radar.optInt("strength")}%  (via Bluetooth)")
            .setPriority(NotificationCompat.PRIORITY_HIGH).setCategory(NotificationCompat.CATEGORY_ALARM)
            .setContentIntent(PendingIntent.getActivity(this, 0, Intent(this, DeckActivity::class.java), PendingIntent.FLAG_IMMUTABLE)).build())
        else nm.cancel(PhoneSensorsService.ALERT_ID)
        lastAlert = alert
    }

    @Suppress("unused")
    private fun maybeJoinDeckNetLegacy(hello: JSONObject) {
        if (Build.VERSION.SDK_INT < 29) return
        val dn = hello.optJSONObject("decknet") ?: return
        val up = dn.optBoolean("up", false); val ssid = dn.optString("ssid", ""); val psk = dn.optString("psk", "")
        val cm = getSystemService(ConnectivityManager::class.java)
        if (!up || ssid.isBlank() || psk.isBlank()) { netCallback?.let { runCatching { cm.unregisterNetworkCallback(it) } }; netCallback = null; BtLink.deckNetwork = null; return }
        if (netCallback != null) return
        val reachable = runCatching { DeckApi.get(this, "/state", 2500).code == 200 }.getOrDefault(false)
        if (reachable) return
        val spec = WifiNetworkSpecifier.Builder().setSsid(ssid).setWpa2Passphrase(psk).build()
        val req = NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI).removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET).setNetworkSpecifier(spec).build()
        val cb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) { BtLink.deckNetwork = network; setStatus("on DeckNet for the deck's data") }
            override fun onLost(network: Network) { if (BtLink.deckNetwork == network) BtLink.deckNetwork = null }
            override fun onUnavailable() { netCallback = null; setStatus("DeckNet not reachable") }
        }
        netCallback = cb
        runCatching { cm.requestNetwork(req, cb) }.onFailure { netCallback = null }
    }

    private fun setStatus(s: String) { BtLink.status = s; runCatching { getSystemService(NotificationManager::class.java).notify(NOTE_ID, note(s)) } }

    private fun sleep(ms: Long) { try { Thread.sleep(ms) } catch (_: InterruptedException) {} }

    private fun note(text: String): Notification = NotificationCompat.Builder(this, CH)
        .setSmallIcon(android.R.drawable.stat_sys_data_bluetooth).setContentTitle("Deck Bluetooth link").setContentText(text).setOngoing(true)
        .setContentIntent(PendingIntent.getActivity(this, 0, Intent(this, HomeActivity::class.java), PendingIntent.FLAG_IMMUTABLE))
        .addAction(0, "Stop", PendingIntent.getService(this, 2, Intent(this, BtLinkService::class.java).setAction(ACTION_STOP), PendingIntent.FLAG_IMMUTABLE)).build()

    override fun onDestroy() {
        running = false; BtLink.service = null; runCatching { socket?.close() }; thread?.interrupt()
        netCallback?.let { runCatching { getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(it) } }
        BtLink.connected = false; BtLink.out = null; BtLink.deckNetwork = null; BtLink.status = "off"
        super.onDestroy()
    }

    companion object { const val CH = "bt-link"; const val NOTE_ID = 7103; const val ACTION_STOP = "com.cyberdeck.deckd.BT_LINK_STOP" }
}
