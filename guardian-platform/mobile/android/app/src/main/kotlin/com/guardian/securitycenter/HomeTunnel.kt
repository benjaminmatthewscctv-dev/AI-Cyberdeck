package com.guardian.securitycenter

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.VpnService
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import com.wireguard.android.backend.GoBackend
import com.wireguard.android.backend.Tunnel
import com.wireguard.config.Config
import com.wireguard.config.InetNetwork
import com.wireguard.config.Interface
import com.wireguard.config.Peer
import com.wireguard.crypto.Key
import com.wireguard.crypto.KeyPair
import org.json.JSONArray
import org.json.JSONObject
import java.net.InetSocketAddress
import java.security.KeyStore
import java.util.concurrent.Executors
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Part 6 — "Home protection when away": Guardian's own WireGuard tunnel to the home PC, built on the official
 * WireGuard Android library (GoBackend, the audited wireguard-go). No homemade crypto: the library makes the keypair and
 * runs the protocol; this file only keeps the keys safe, enrols the phone and decides when the tunnel runs.
 *
 *  * Keys: the phone makes its own Curve25519 keypair. The private key (and the preshared key the PC hands back) are
 *    sealed with an AES-256-GCM key that lives in the Android Keystore and never leaves it; only the sealed bytes are
 *    stored. Only the PUBLIC key is ever sent. Keys are never logged.
 *  * Enrol: POST /api/f/tunnel/enroll {public_key} with the phone's device token (PhoneAlerts' node helper).
 *  * Auto mode (default on): on a non-cellular network where Guardian answers at its LAN IP
 *    (http://<guardian_lan_ip>:8080/api/health within 800 ms, probed on THAT network so the tunnel itself can't answer),
 *    the phone is home and the tunnel rests (the router's DNS already sends it through Guardian); anywhere else it runs.
 *    No location permission: "home" is "Guardian answers on the local network".
 *  * [HomeTunnelWatch] is a quiet foreground service that holds the network callback while the switch is on, so the
 *    tunnel can come up when the phone leaves home even if the app has been closed (Android does not let a background
 *    app start a VPN service).
 */
object HomeTunnel {
    const val VPN_REQUEST = 4410
    private const val TUNNEL_NAME = "guardian-home"
    private const val PREFS = "home_tunnel"
    private const val KEY_ALIAS = "guardian_home_tunnel_v1"
    private const val PROBE_MS = 800
    private const val HEALTH_PORT = 8080
    private val io = Executors.newSingleThreadExecutor()

    @Volatile private var backend: GoBackend? = null
    @Volatile private var upSince = 0L
    @Volatile private var lastBounce = 0L
    @Volatile private var lastConsentNote = 0L
    /** Last decision of auto mode: true at home, false away, null not known (no network). */
    @Volatile private var home: Boolean? = null
    /** Why the tunnel is not running although it should: "consent" (another VPN app took over) or "error". */
    @Volatile private var paused: String? = null

    private object GuardianTunnel : Tunnel {
        override fun getName() = TUNNEL_NAME
        override fun onStateChange(newState: Tunnel.State) { if (newState == Tunnel.State.DOWN) upSince = 0L }
    }

    /** Asked of the library itself, so a VPN that Android took away (another VPN app, "Disconnect") reads as down. */
    private fun isUp() = backend?.getState(GuardianTunnel) == Tunnel.State.UP

    private fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun enrolled(ctx: Context) = prefs(ctx).contains("cfg") && prefs(ctx).contains("pk")
    fun enabled(ctx: Context) = prefs(ctx).getBoolean("enabled", false) && enrolled(ctx)
    fun auto(ctx: Context) = prefs(ctx).getBoolean("auto", true)

    /** Run [f] off the main thread; hand its result back on the main thread. */
    fun async(f: () -> Any?, done: (Any?) -> Unit) {
        val main = Handler(Looper.getMainLooper())
        io.execute { val r = try { f() } catch (_: Throwable) { mapOf("ok" to false, "error" to "Something went wrong on this phone. Try again.") }; main.post { done(r) } }
    }

    private fun backend(ctx: Context): GoBackend = backend ?: synchronized(this) {
        backend ?: GoBackend(ctx.applicationContext).also {
            backend = it
            // Android's "Always-on VPN" starts the library's VPN service on its own: bring the tunnel up (or let it rest at home)
            GoBackend.setAlwaysOnCallback { evaluateAsync(ctx.applicationContext) }
        }
    }

    // ------------------------------------------------------------------ keys (Android Keystore AES-GCM wrapping)
    private fun aesKey(create: Boolean): SecretKey? {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getKey(KEY_ALIAS, null) as? SecretKey)?.let { return it }
        if (!create) return null
        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        gen.init(KeyGenParameterSpec.Builder(KEY_ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256).setRandomizedEncryptionRequired(true).build())
        return gen.generateKey()
    }

    private fun seal(plain: ByteArray): String {
        val c = Cipher.getInstance("AES/GCM/NoPadding"); c.init(Cipher.ENCRYPT_MODE, aesKey(true))
        val ct = c.doFinal(plain)
        return Base64.encodeToString(c.iv, Base64.NO_WRAP) + "." + Base64.encodeToString(ct, Base64.NO_WRAP)
    }

    private fun open(sealed: String?): ByteArray? {
        if (sealed.isNullOrEmpty()) return null
        val parts = sealed.split('.'); if (parts.size != 2) return null
        val key = aesKey(false) ?: return null
        val c = Cipher.getInstance("AES/GCM/NoPadding")
        c.init(Cipher.DECRYPT_MODE, key, GCMParameterSpec(128, Base64.decode(parts[0], Base64.NO_WRAP)))
        return c.doFinal(Base64.decode(parts[1], Base64.NO_WRAP))
    }

    /** The phone's keypair, made on first use. The private half exists in memory only while a config is built. */
    private fun keyPair(ctx: Context, create: Boolean): KeyPair? {
        val p = prefs(ctx)
        try {
            open(p.getString("pk", null))?.let { raw -> try { return KeyPair(Key.fromBytes(raw)) } finally { raw.fill(0) } }
        } catch (_: Exception) { /* Keystore key gone (e.g. screen lock reset): make a fresh pair and enrol again */ }
        if (!create) return null
        val kp = KeyPair()
        val raw = kp.privateKey.bytes
        try { p.edit().putString("pk", seal(raw)).putString("pub", kp.publicKey.toBase64()).apply() } finally { raw.fill(0) }
        return kp
    }

    // ------------------------------------------------------------------ enrolment
    private fun fail(msg: String) = mapOf("ok" to false, "error" to msg)

    /** POST the public key to the home PC and keep what it hands back. Re-enrolling replaces this phone's peer. */
    fun enroll(ctx: Context, name: String?): Map<String, Any?> {
        val kp = try { keyPair(ctx, true) } catch (_: Exception) { null } ?: return fail("This phone could not make its tunnel key. Restart the phone and try again.")
        val body = JSONObject().put("public_key", kp.publicKey.toBase64())
        if (!name.isNullOrBlank()) body.put("name", name.trim().take(60))
        val r = PhoneAlerts.request(ctx, "POST", "/api/f/tunnel/enroll", body)
            ?: return fail("Guardian at home did not answer. Try again when this phone can reach it.")
        if (r.code != 200) {
            val detail = r.json.optString("detail").ifBlank { r.json.optString("message") }
            return fail(detail.ifBlank { if (r.code == 401) "This phone is not linked to Security Center." else "Guardian at home said no (${r.code})." })
        }
        val j = r.json
        val psk = j.optString("preshared_key")
        val homeNets = j.optJSONObject("home_networks") ?: JSONObject()
        val allowed = when (val a = j.opt("allowed_ips")) {
            is JSONArray -> (0 until a.length()).joinToString(", ") { a.optString(it) }
            is String -> a
            else -> "0.0.0.0/0, ::/0"
        }.ifBlank { "0.0.0.0/0, ::/0" }
        val cfg = JSONObject()
            .put("address", j.optString("address")).put("dns", j.optString("dns"))
            .put("endpoint", j.optString("endpoint")).put("server_public_key", j.optString("server_public_key"))
            .put("allowed_ips", allowed).put("keepalive", j.optInt("keepalive", 25))
            .put("lan_subnet", homeNets.optString("lan_subnet")).put("guardian_lan_ip", homeNets.optString("guardian_lan_ip"))
            .put("gateway_hint", homeNets.optString("gateway_hint"))
        if (cfg.optString("address").isBlank() || cfg.optString("endpoint").isBlank() || cfg.optString("server_public_key").isBlank())
            return fail("Guardian at home is not ready for this yet. Finish the setup on the home PC first.")
        val sealedPsk = try { if (psk.isBlank()) "" else seal(psk.toByteArray()) } catch (_: Exception) { return fail("This phone could not store its tunnel key safely.") }
        if (build(kp, cfg, psk) == null) return fail("Guardian at home sent a setting this phone could not use. Ask for help with the setup.")
        prefs(ctx).edit().putString("cfg", cfg.toString()).putString("psk", sealedPsk).apply()
        return mapOf("ok" to true)
    }

    private fun endpointWithPort(e: String): String {
        val v = e.trim()
        return when {
            v.startsWith("[") -> if (v.contains("]:")) v else "$v:51820"
            v.count { it == ':' } > 1 -> "[$v]:51820"                    // a bare IPv6 address
            v.contains(':') -> v
            else -> "$v:51820"
        }
    }

    private fun build(kp: KeyPair, cfg: JSONObject, psk: String): Config? = try {
        val iface = Interface.Builder().setKeyPair(kp).parseAddresses(cfg.optString("address"))
        cfg.optString("dns").takeIf { it.isNotBlank() }?.let { iface.parseDnsServers(it) }
        val peer = Peer.Builder().parsePublicKey(cfg.optString("server_public_key"))
            .parseAllowedIPs(cfg.optString("allowed_ips")).parseEndpoint(endpointWithPort(cfg.optString("endpoint")))
            .setPersistentKeepalive(cfg.optInt("keepalive", 25).coerceIn(0, 600))
        if (psk.isNotBlank()) peer.parsePreSharedKey(psk)
        Config.Builder().setInterface(iface.build()).addPeer(peer.build()).build()
    } catch (_: Exception) { null }

    private fun config(ctx: Context): Config? {
        val p = prefs(ctx)
        val cfg = try { JSONObject(p.getString("cfg", null) ?: return null) } catch (_: Exception) { return null }
        val kp = try { keyPair(ctx, false) } catch (_: Exception) { null } ?: return null
        val pskRaw = try { open(p.getString("psk", null)) } catch (_: Exception) { null }
        val psk = pskRaw?.let { String(it) } ?: ""
        pskRaw?.fill(0)
        return build(kp, cfg, psk)
    }

    private fun cfgJson(ctx: Context): JSONObject = try { JSONObject(prefs(ctx).getString("cfg", null) ?: "{}") } catch (_: Exception) { JSONObject() }

    // ------------------------------------------------------------------ switches
    /** Turn the feature on/off. On: the watcher starts and decides up/down. Off: the tunnel goes down and the watcher stops. */
    fun setEnabled(ctx: Context, on: Boolean) {
        prefs(ctx).edit().putBoolean("enabled", on).apply()
        paused = null
        if (on) HomeTunnelWatch.start(ctx) else { down(ctx); HomeTunnelWatch.stop(ctx) }
    }

    fun setAuto(ctx: Context, on: Boolean) { prefs(ctx).edit().putBoolean("auto", on).apply(); evaluate(ctx) }

    /** "Remove this phone": the tunnel goes down and every key and setting is wiped from this phone. */
    fun forget(ctx: Context) {
        setEnabled(ctx, false)
        prefs(ctx).edit().clear().apply()
        try { KeyStore.getInstance("AndroidKeyStore").apply { load(null) }.deleteEntry(KEY_ALIAS) } catch (_: Exception) { }
        home = null; paused = null
    }

    private fun up(ctx: Context): Boolean {
        if (isUp()) return true
        if (VpnService.prepare(ctx) != null) {                     // consent missing or another VPN app holds it: don't fight it
            paused = "consent"
            val now = System.currentTimeMillis()
            if (now - lastConsentNote > 6 * 3600_000L) {
                lastConsentNote = now
                PhoneAlerts.notify(ctx, 7302, "Home protection when away is paused",
                    "Another VPN app is on, or Android needs your OK again. Open Security Center → Protect → Away from home to turn it back on.")
            }
            return false
        }
        val cfg = config(ctx) ?: run { paused = "error"; return false }
        return try {
            backend(ctx).setState(GuardianTunnel, Tunnel.State.UP, cfg)
            upSince = System.currentTimeMillis(); paused = null; true
        } catch (_: Exception) { paused = "error"; false }
    }

    private fun down(ctx: Context) {
        if (!isUp()) return
        try { backend(ctx).setState(GuardianTunnel, Tunnel.State.DOWN, null) } catch (_: Exception) { }
        upSince = 0L
    }

    fun evaluateAsync(ctx: Context) { io.execute { try { evaluate(ctx) } catch (_: Throwable) { } } }

    /** Decide up or down now. Runs on the single tunnel thread. */
    fun evaluate(ctx: Context) {
        if (!enabled(ctx)) { down(ctx); return }
        if (!auto(ctx)) { home = null; up(ctx); bounceIfStale(ctx); HomeTunnelWatch.refresh(ctx); return }
        val h = atHome(ctx)
        if (h != null) home = h
        when (h) {
            true -> { down(ctx); paused = null }
            false -> { up(ctx); bounceIfStale(ctx) }
            null -> { }                                            // no network at all: leave things as they are
        }
        HomeTunnelWatch.refresh(ctx)
    }

    /** The home's internet address can change (no dynamic-DNS name): if home has not answered for 3 minutes, start over,
     *  which looks the address up again. At most every 5 minutes. */
    private fun bounceIfStale(ctx: Context) {
        if (!isUp()) return
        val now = System.currentTimeMillis()
        val hs = handshake(ctx)
        val since = if (hs > 0) hs else upSince
        if (since > 0 && now - since > 180_000 && now - lastBounce > 300_000) {
            lastBounce = now
            down(ctx); up(ctx)
        }
    }

    private fun stats(ctx: Context): Triple<Long, Long, Long>? = try {
        if (!isUp()) null else backend(ctx).getStatistics(GuardianTunnel).let { s ->
            val k = s.peers().firstOrNull()
            val ps = k?.let { s.peer(it) }
            Triple(ps?.latestHandshakeEpochMillis() ?: 0L, s.totalRx(), s.totalTx())
        }
    } catch (_: Exception) { null }

    private fun handshake(ctx: Context) = stats(ctx)?.first ?: 0L

    // ------------------------------------------------------------------ "am I home?"
    /** true = a non-cellular network where Guardian answers at its LAN IP; false = connected elsewhere; null = no network. */
    @Suppress("DEPRECATION")
    private fun atHome(ctx: Context): Boolean? {
        val ip = cfgJson(ctx).optString("guardian_lan_ip").trim()
        val cm = ctx.getSystemService(ConnectivityManager::class.java) ?: return null
        var any = false
        for (n in cm.allNetworks) {
            val caps = cm.getNetworkCapabilities(n) ?: continue
            if (caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) continue
            if (!caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)) continue
            any = true
            if (caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)) continue
            if (IPV4.matches(ip) && probe(n, ip)) return true
        }
        return if (any) false else null
    }

    private val IPV4 = Regex("""^(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}$""")

    /** GET /api/health on [ip]:8080, on THAT network (so the tunnel can't answer for it), within 800 ms in total.
     *  A plain socket on purpose: it is a reachability check that carries nothing private, and works whatever the
     *  app's cleartext-HTTP policy is. */
    private fun probe(n: Network, ip: String): Boolean {
        val deadline = System.nanoTime() + PROBE_MS * 1_000_000L
        fun left() = ((deadline - System.nanoTime()) / 1_000_000L).toInt()
        return try {
            n.socketFactory.createSocket().use { s ->
                s.connect(InetSocketAddress(ip, HEALTH_PORT), PROBE_MS)
                s.soTimeout = left().coerceAtLeast(1)
                s.getOutputStream().write("GET /api/health HTTP/1.1\r\nHost: $ip:$HEALTH_PORT\r\nConnection: close\r\n\r\n".toByteArray())
                val buf = ByteArray(1024); var len = 0
                val input = s.getInputStream()
                while (len < buf.size && left() > 0) {
                    s.soTimeout = left().coerceAtLeast(1)
                    val r = input.read(buf, len, buf.size - len); if (r < 0) break; len += r
                    val text = String(buf, 0, len)
                    if (text.contains("\r\n\r\n") && text.contains("\"ok\"")) break
                }
                val text = String(buf, 0, len)
                text.startsWith("HTTP/1.") && text.substringBefore("\r\n").contains(" 200") &&
                    Regex(""""ok"\s*:\s*true""").containsMatchIn(text.substringAfter("\r\n\r\n", ""))
            }
        } catch (_: Exception) { false }
    }

    // ------------------------------------------------------------------ status for Flutter
    fun status(ctx: Context): Map<String, Any?> {
        val cfg = cfgJson(ctx)
        val st = stats(ctx)
        var alwaysOn: Boolean? = null; var lockdown: Boolean? = null
        if (isUp()) try { alwaysOn = backend(ctx).isAlwaysOn; lockdown = backend(ctx).isLockdownEnabled } catch (_: Exception) { }
        return mapOf(
            "available" to true,
            "enrolled" to enrolled(ctx), "enabled" to enabled(ctx), "auto" to auto(ctx),
            "up" to (isUp()), "home" to home, "paused" to paused,
            "consent" to (VpnService.prepare(ctx) == null),
            "handshake_ms" to (st?.first ?: 0L), "rx" to (st?.second ?: 0L), "tx" to (st?.third ?: 0L),
            "up_since_ms" to upSince,
            "address" to cfg.optString("address"), "endpoint" to cfg.optString("endpoint"),
            "always_on" to alwaysOn, "lockdown" to lockdown,
        )
    }

    /** One line for the watcher's notification. */
    fun summary(ctx: Context): String = when {
        isUp() -> "Connected through home"
        paused == "consent" -> "Paused: another VPN app is on"
        paused == "error" -> "Could not reach home. Trying again."
        home == true -> "At home: the home Wi-Fi protects this phone"
        else -> "Watching for when you leave home"
    }
}

/** Holds the network callback while "Home protection when away" is on, as a quiet low-priority notification. */
class HomeTunnelWatch : Service() {
    companion object {
        private const val CHANNEL = "home_tunnel"
        private const val ID = 7301
        @Volatile private var running = false

        fun start(ctx: Context) {
            try { ContextCompat.startForegroundService(ctx, Intent(ctx, HomeTunnelWatch::class.java)) } catch (_: Exception) { HomeTunnel.evaluateAsync(ctx) }
        }
        fun stop(ctx: Context) { try { ctx.stopService(Intent(ctx, HomeTunnelWatch::class.java)) } catch (_: Exception) { } }

        fun refresh(ctx: Context) {
            if (!running) return
            try { ctx.getSystemService(NotificationManager::class.java).notify(ID, note(ctx)) } catch (_: Exception) { }
        }

        private fun note(ctx: Context): Notification {
            val nm = ctx.getSystemService(NotificationManager::class.java)
            if (nm.getNotificationChannel(CHANNEL) == null) {
                nm.createNotificationChannel(NotificationChannel(CHANNEL, "Home protection when away", NotificationManager.IMPORTANCE_LOW).apply {
                    description = "Shows whether this phone is protected through home."; setShowBadge(false)
                })
            }
            val open = Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            val pi = PendingIntent.getActivity(ctx, ID, open, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
            return NotificationCompat.Builder(ctx, CHANNEL).setSmallIcon(android.R.drawable.ic_lock_lock)
                .setContentTitle("Home protection when away").setContentText(HomeTunnel.summary(ctx))
                .setOngoing(true).setOnlyAlertOnce(true).setPriority(NotificationCompat.PRIORITY_LOW)
                .setCategory(NotificationCompat.CATEGORY_SERVICE).setContentIntent(pi).build()
        }
    }

    private val main = Handler(Looper.getMainLooper())
    private var cb: ConnectivityManager.NetworkCallback? = null
    private val seen = HashMap<Network, String>()
    private val evaluate = Runnable { HomeTunnel.evaluateAsync(applicationContext) }
    private val tick = object : Runnable {
        override fun run() { HomeTunnel.evaluateAsync(applicationContext); main.postDelayed(this, 120_000) }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    /** Every startForegroundService() must be answered with startForeground(), also when the service is already running. */
    private fun goForeground(): Boolean = try {
        ServiceCompat.startForeground(this, ID, note(this), if (Build.VERSION.SDK_INT >= 34) ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE else 0)
        true
    } catch (_: Exception) { false }

    override fun onCreate() {
        super.onCreate()
        if (!goForeground()) { stopSelf(); return }
        running = true
        val cm = getSystemService(ConnectivityManager::class.java)
        val c = object : ConnectivityManager.NetworkCallback() {
            private fun changed(n: Network, key: String?) {
                synchronized(seen) { if (key == null) { if (seen.remove(n) == null) return } else if (seen.put(n, key) == key) return }
                main.removeCallbacks(evaluate); main.postDelayed(evaluate, 1500)       // settle first: Wi-Fi often flaps on arrival
            }
            override fun onAvailable(n: Network) = changed(n, "new")
            override fun onLost(n: Network) = changed(n, null)
            override fun onCapabilitiesChanged(n: Network, caps: NetworkCapabilities) {
                // only what matters for "home" (signal-strength updates are ignored)
                changed(n, "${caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)}${caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)}" +
                    "${caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)}${caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)}")
            }
        }
        // a default NetworkRequest already excludes VPNs (NOT_VPN), so the tunnel itself never triggers this
        try { cm.registerNetworkCallback(NetworkRequest.Builder().addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET).build(), c); cb = c } catch (_: Exception) { }
        main.postDelayed(tick, 120_000)
        HomeTunnel.evaluateAsync(applicationContext)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        goForeground()
        if (!HomeTunnel.enabled(this)) { stopSelf(); return START_NOT_STICKY }
        HomeTunnel.evaluateAsync(applicationContext)
        return START_STICKY
    }

    override fun onDestroy() {
        running = false
        main.removeCallbacks(tick); main.removeCallbacks(evaluate)
        cb?.let { try { getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(it) } catch (_: Exception) { } }
        cb = null
        super.onDestroy()
    }
}

/** After a restart or an app update, carry on watching if the switch was on. */
class HomeTunnelBoot : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED && intent.action != Intent.ACTION_MY_PACKAGE_REPLACED) return
        if (HomeTunnel.enabled(ctx)) HomeTunnelWatch.start(ctx)
    }
}
