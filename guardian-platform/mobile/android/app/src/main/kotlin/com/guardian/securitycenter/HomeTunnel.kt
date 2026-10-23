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
import java.net.Inet4Address
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.security.KeyStore
import java.util.concurrent.Executors
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Part 6 — "Home protection when away": Guardian's own WireGuard tunnel to the home PC, built on the official
 * WireGuard Android library (GoBackend, the audited wireguard-go). No homemade crypto: the library makes the keypair and
 * runs the protocol; this file only keeps the keys safe, enrols the phone and decides which way the tunnel runs.
 *
 *  * Keys: the phone makes its own Curve25519 keypair. The private key (and the preshared key the PC hands back) are
 *    sealed with an AES-256-GCM key that lives in the Android Keystore and never leaves it; only the sealed bytes are
 *    stored. Only the PUBLIC key is ever sent. Keys are never logged.
 *  * Enrol: POST /api/f/tunnel/enroll {public_key} with the phone's device token (PhoneAlerts' node helper).
 *  * Two profiles from the same keys and tunnel address (DNS 10.66.66.1 in both, so every lookup is filtered):
 *      - AWAY  — Endpoint = the home name from enrol (through the internet and the router's port forward).
 *      - LOCAL — "Local network mode": Endpoint = guardian_lan_ip:51820, straight to the home PC over the home Wi-Fi.
 *    AllowedIPs is the full tunnel (0.0.0.0/0, ::/0), or with "Keep local devices direct" (on by default) its exact
 *    complement minus the local ranges (TunnelRoutes.kt), so TVs, printers and a display on the phone's hotspot are
 *    reached directly. The tunnel never has to go down for Android's "Always-on VPN" / "Block connections without VPN".
 *  * Auto mode (default on): on a non-cellular network where Guardian answers at its LAN IP
 *    (http://<guardian_lan_ip>:8080/api/health within 800 ms, probed on THAT network so the tunnel itself can't answer)
 *    the phone is home → LOCAL (or, with "Turn off at home" and no Always-on, the tunnel rests); anywhere else → AWAY.
 *    Switching profiles is one backend.setState(UP, newConfig): the library swaps the running tunnel's config inside a
 *    single call (it closes the old interface and opens the new one back to back), with no separate down/up from here.
 *  * Always-on VPN: when Android starts the library's VPN service itself (boot, update, Always-on just switched on),
 *    GoBackend calls the always-on callback, which GuardianApp installs at process start (the library keeps it in a
 *    static field that is read in VpnService.onStartCommand, so it must be set before any GoBackend exists).
 *  * [HomeTunnelWatch] is a quiet foreground service that holds the network callback while the switch is on, so the
 *    tunnel can switch profiles when the phone leaves or reaches home even if the app has been closed.
 */
object HomeTunnel {
    const val VPN_REQUEST = 4410
    const val AWAY = "away"
    const val LOCAL = "local"
    private const val TUNNEL_NAME = "guardian-home"
    private const val PREFS = "home_tunnel"
    private const val KEY_ALIAS = "guardian_home_tunnel_v1"
    private const val PROBE_MS = 800
    private const val HEALTH_PORT = 8080
    private const val WG_PORT = 51820
    /** Local network mode that has not shaken hands within this long falls back to AWAY on the home Wi-Fi. */
    private const val LOCAL_GRACE_MS = 45_000L
    private const val LOCAL_RETRY_MS = 30 * 60_000L
    private val io = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())

    @Volatile private var backend: GoBackend? = null
    @Volatile private var upSince = 0L
    @Volatile private var lastBounce = 0L
    @Volatile private var lastConsentNote = 0L
    /** Last decision of auto mode: true at home, false away, null not known (no network). */
    @Volatile private var home: Boolean? = null
    /** Why the tunnel is not running although it should: "consent" (another VPN app took over) or "error". */
    @Volatile private var paused: String? = null
    /** The profile now running (AWAY / LOCAL), and a fingerprint of its config (profile, endpoint, AllowedIPs: no keys). */
    @Volatile private var mode: String? = null
    @Volatile private var appliedKey: String? = null
    @Volatile private var appliedAt = 0L
    /** Local network mode did not shake hands (e.g. the PC's firewall): use AWAY at home until this time. */
    @Volatile private var localFailUntil = 0L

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
    /** "Turn off at home" (off by default): rest the tunnel on the home Wi-Fi instead of Local network mode. */
    fun homeOff(ctx: Context) = prefs(ctx).getBoolean("home_off", false)
    /** "Keep local devices direct" (on by default). */
    fun direct(ctx: Context) = prefs(ctx).getBoolean("direct", true)

    /** Run [f] off the main thread; hand its result back on the main thread. */
    fun async(f: () -> Any?, done: (Any?) -> Unit) {
        io.execute { val r = try { f() } catch (_: Throwable) { mapOf("ok" to false, "error" to "Something went wrong on this phone. Try again.") }; main.post { done(r) } }
    }

    /** Called from GuardianApp.onCreate, before anything else: Android's Always-on VPN can start the library's VPN
     *  service in a fresh process (at boot, after an update), and GoBackend only calls a callback that is already set. */
    fun installAlwaysOn(app: Context) {
        val ctx = app.applicationContext
        GoBackend.setAlwaysOnCallback { onAlwaysOn(ctx) }
    }

    private fun backend(ctx: Context): GoBackend = backend ?: synchronized(this) {
        backend ?: GoBackend(ctx.applicationContext).also {
            backend = it
            installAlwaysOn(ctx)
        }
    }

    /** Android started the VPN service itself (Always-on VPN): bring up the right profile now. Main thread: stay quick. */
    private fun onAlwaysOn(ctx: Context) {
        prefs(ctx).edit().putBoolean("ao", true).putLong("ao_ms", System.currentTimeMillis()).apply()
        io.execute {
            try {
                if (!enrolled(ctx)) {
                    PhoneAlerts.notify(ctx, 7303, "Home protection isn't set up yet",
                        "Android's Always-on VPN started Security Center, but this phone isn't set up for home protection. Open Security Center → Protect → Away from home.")
                    return@execute
                }
                // Always-on VPN is set to Security Center in Android's settings: that is the person's choice, so the switch follows it
                if (!prefs(ctx).getBoolean("enabled", false)) prefs(ctx).edit().putBoolean("enabled", true).apply()
                main.post { HomeTunnelWatch.start(ctx) }
                evaluate(ctx)
            } catch (_: Throwable) { }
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

    private val IPV4 = Regex("""^(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}$""")

    /** "192.168.1.32:51820" (an IPv4 address on the home network and a port), else null. */
    private fun cleanLocalEndpoint(v: String?): String? {
        val t = v?.trim().orEmpty()
        val host = t.substringBefore(':'); val port = t.substringAfter(':', WG_PORT.toString()).toIntOrNull() ?: return null
        return if (IPV4.matches(host) && port in 1..65535) "$host:$port" else null
    }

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
            else -> TunnelRoutes.FULL
        }.ifBlank { TunnelRoutes.FULL }
        val lanIp = homeNets.optString("guardian_lan_ip").trim()
        val cfg = JSONObject()
            .put("address", j.optString("address")).put("dns", j.optString("dns"))
            .put("endpoint", j.optString("endpoint")).put("server_public_key", j.optString("server_public_key"))
            .put("allowed_ips", allowed).put("keepalive", j.optInt("keepalive", 25))
            .put("lan_subnet", homeNets.optString("lan_subnet")).put("guardian_lan_ip", lanIp)
            .put("gateway_hint", homeNets.optString("gateway_hint"))
            .put("local_endpoint", cleanLocalEndpoint(j.optString("local_endpoint")) ?: cleanLocalEndpoint(lanIp) ?: "")
            .put("lan_ok", j.optBoolean("lan_ok", true))
        if (cfg.optString("address").isBlank() || cfg.optString("endpoint").isBlank() || cfg.optString("server_public_key").isBlank())
            return fail("Guardian at home is not ready for this yet. Finish the setup on the home PC first.")
        val sealedPsk = try { if (psk.isBlank()) "" else seal(psk.toByteArray()) } catch (_: Exception) { return fail("This phone could not store its tunnel key safely.") }
        if (build(kp, cfg, psk, AWAY, false) == null) return fail("Guardian at home sent a setting this phone could not use. Ask for help with the setup.")
        prefs(ctx).edit().putString("cfg", cfg.toString()).putString("psk", sealedPsk).apply()
        appliedKey = null; localFailUntil = 0L
        return mapOf("ok" to true)
    }

    /** The home PC's latest word on Local network mode (from GET /api/f/tunnel/status, passed on by the screen). */
    fun serverInfo(ctx: Context, localEndpoint: String?, lanOk: Boolean?) {
        if (!enrolled(ctx)) return
        val cfg = cfgJson(ctx)
        var changed = false
        cleanLocalEndpoint(localEndpoint)?.let { if (it != cfg.optString("local_endpoint")) { cfg.put("local_endpoint", it); changed = true } }
        if (lanOk != null && lanOk != cfg.optBoolean("lan_ok", true)) { cfg.put("lan_ok", lanOk); changed = true; if (lanOk) localFailUntil = 0L }
        if (changed) { prefs(ctx).edit().putString("cfg", cfg.toString()).apply(); evaluateAsync(ctx) }
    }

    private fun endpointWithPort(e: String): String {
        val v = e.trim()
        return when {
            v.startsWith("[") -> if (v.contains("]:")) v else "$v:$WG_PORT"
            v.count { it == ':' } > 1 -> "[$v]:$WG_PORT"                 // a bare IPv6 address
            v.contains(':') -> v
            else -> "$v:$WG_PORT"
        }
    }

    private fun localEndpoint(cfg: JSONObject): String? =
        cleanLocalEndpoint(cfg.optString("local_endpoint")) ?: cleanLocalEndpoint(cfg.optString("guardian_lan_ip"))

    /** AllowedIPs for a profile. Direct: the complement of the local ranges, keeping the tunnel's own subnet and DNS inside. */
    private fun allowedFor(cfg: JSONObject, direct: Boolean, profile: String = AWAY): String {
        if (!direct) return cfg.optString("allowed_ips").ifBlank { TunnelRoutes.FULL }
        // Away, the home PC's own home-network address must stay in the tunnel too: it is a private address, so the
        // "local devices direct" ranges would otherwise send it to the hotspot / hotel Wi-Fi, where it isn't, and the
        // app's backup address (http://<it>:8080) would stop answering (build 9's "nodes are not answering").
        val lanIp = cfg.optString("guardian_lan_ip").trim().takeIf { profile != LOCAL && IPV4.matches(it) }
        val keep = listOfNotNull(TunnelRoutes.subnet24(cfg.optString("address")) ?: TunnelRoutes.TUNNEL_SUBNET,
            cfg.optString("dns").split(',').map { it.trim() }.firstOrNull { IPV4.matches(it) }?.let { "$it/32" },
            lanIp?.let { "$it/32" })
        return TunnelRoutes.allowedIps(true, keep)
    }

    /** (config, fingerprint) for [profile]; the fingerprint holds no key material. */
    private fun build(kp: KeyPair, cfg: JSONObject, psk: String, profile: String, direct: Boolean): Pair<Config, String>? = try {
        val endpoint = if (profile == LOCAL) localEndpoint(cfg) ?: throw IllegalStateException("no local endpoint")
                       else endpointWithPort(cfg.optString("endpoint"))
        val allowed = allowedFor(cfg, direct, profile)
        val iface = Interface.Builder().setKeyPair(kp).parseAddresses(cfg.optString("address"))
        cfg.optString("dns").takeIf { it.isNotBlank() }?.let { iface.parseDnsServers(it) }
        val peer = Peer.Builder().parsePublicKey(cfg.optString("server_public_key"))
            .parseAllowedIPs(allowed).parseEndpoint(endpoint)
            .setPersistentKeepalive(cfg.optInt("keepalive", 25).coerceIn(0, 600))
        if (psk.isNotBlank()) peer.parsePreSharedKey(psk)
        Config.Builder().setInterface(iface.build()).addPeer(peer.build()).build() to "$profile|$endpoint|$allowed"
    } catch (_: Exception) { null }

    private fun config(ctx: Context, profile: String, direct: Boolean): Pair<Config, String>? {
        val p = prefs(ctx)
        val cfg = try { JSONObject(p.getString("cfg", null) ?: return null) } catch (_: Exception) { return null }
        val kp = try { keyPair(ctx, false) } catch (_: Exception) { null } ?: return null
        val pskRaw = try { open(p.getString("psk", null)) } catch (_: Exception) { null }
        val psk = pskRaw?.let { String(it) } ?: ""
        pskRaw?.fill(0)
        return build(kp, cfg, psk, profile, direct)
    }

    private fun cfgJson(ctx: Context): JSONObject = try { JSONObject(prefs(ctx).getString("cfg", null) ?: "{}") } catch (_: Exception) { JSONObject() }

    // ------------------------------------------------------------------ Always-on VPN / lockdown (API 29+, read from the running service)
    /** Read Always-on / "Block connections without VPN" from the library's running VPN service and remember it.
     *  False when the service is not running (Android only tells a VPN app while its service runs). */
    private fun readAlwaysOn(ctx: Context): Boolean {
        if (Build.VERSION.SDK_INT < 29) return false
        val b = backend ?: return false
        return try {
            val ao = b.isAlwaysOn; val ld = b.isLockdownEnabled
            prefs(ctx).edit().putBoolean("ao", ao).putBoolean("ld", ld).putLong("ao_ms", System.currentTimeMillis()).apply()
            true
        } catch (_: Throwable) { false }                            // service not running (TimeoutException) or older API
    }

    private fun alwaysOnSeen(ctx: Context) = prefs(ctx).getBoolean("ao", false)
    private fun lockdownSeen(ctx: Context) = prefs(ctx).getBoolean("ld", false)

    /** With "Block connections without VPN", Android blocks apps' traffic that is not routed into the VPN (AOSP netd:
     *  the lockdown "prohibit non-VPN" rule comes before the split-tunnel and local-network rules). So at home under
     *  lockdown, local devices go through the home PC (which forwards to the home network) instead of being left out. */
    private fun effectiveDirect(ctx: Context, profile: String) = direct(ctx) && !(profile == LOCAL && lockdownSeen(ctx))

    // ------------------------------------------------------------------ switches
    /** Turn the feature on/off. On: the watcher starts and decides. Off: the tunnel goes down and the watcher stops. */
    fun setEnabled(ctx: Context, on: Boolean) {
        prefs(ctx).edit().putBoolean("enabled", on).apply()
        paused = null
        if (on) HomeTunnelWatch.start(ctx) else { down(ctx); HomeTunnelWatch.stop(ctx) }
    }

    fun setAuto(ctx: Context, on: Boolean) { prefs(ctx).edit().putBoolean("auto", on).apply(); evaluate(ctx) }
    fun setHomeOff(ctx: Context, on: Boolean) { prefs(ctx).edit().putBoolean("home_off", on).apply(); evaluate(ctx) }
    fun setDirect(ctx: Context, on: Boolean) { prefs(ctx).edit().putBoolean("direct", on).apply(); evaluate(ctx) }

    /** "Remove this phone": the tunnel goes down and every key and setting is wiped from this phone. */
    fun forget(ctx: Context) {
        setEnabled(ctx, false)
        prefs(ctx).edit().clear().apply()
        try { KeyStore.getInstance("AndroidKeyStore").apply { load(null) }.deleteEntry(KEY_ALIAS) } catch (_: Exception) { }
        home = null; paused = null; mode = null; appliedKey = null; localFailUntil = 0L
    }

    /** Run [profile]. Already running with the same settings: nothing to do. Running with other settings: ONE
     *  setState(UP, newConfig) — GoBackend swaps the config within that call (no separate down/up from here; under
     *  "Block connections without VPN" Android holds traffic back for that instant rather than letting it out). */
    private fun apply(ctx: Context, profile: String): Boolean {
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
        val d0 = effectiveDirect(ctx, profile)
        val (cfg, key) = config(ctx, profile, d0) ?: run { paused = "error"; return false }
        if (isUp() && key == appliedKey) { mode = profile; paused = null; return true }
        return try {
            backend(ctx).setState(GuardianTunnel, Tunnel.State.UP, cfg)
            val now = System.currentTimeMillis()
            appliedKey = key; appliedAt = now; upSince = now; mode = profile; paused = null
            // now that the service runs, Android says whether "Block connections without VPN" is on; if that changes
            // what may stay direct, apply once more with the right routes
            if (readAlwaysOn(ctx) && effectiveDirect(ctx, profile) != d0) return apply(ctx, profile)
            // Local network mode must shake hands soon; look again just after the grace time (see checkLocal)
            if (profile == LOCAL) main.postDelayed({ evaluateAsync(ctx) }, LOCAL_GRACE_MS + 5_000L)
            true
        } catch (_: Exception) { paused = "error"; false }
    }

    private fun down(ctx: Context) {
        mode = null; appliedKey = null
        if (!isUp()) return
        try { backend(ctx).setState(GuardianTunnel, Tunnel.State.DOWN, null) } catch (_: Exception) { }
        upSince = 0L
    }

    fun evaluateAsync(ctx: Context) { io.execute { try { evaluate(ctx) } catch (_: Throwable) { } } }

    /** At home, stay up (Local network mode) unless "Turn off at home" is chosen AND Android's Always-on VPN is not in
     *  use: with Always-on (and especially "Block connections without VPN") a resting tunnel would leave no internet. */
    private fun keepUpAtHome(ctx: Context) = !homeOff(ctx) || alwaysOnSeen(ctx)

    private fun localUsable(ctx: Context): Boolean {
        val cfg = cfgJson(ctx)
        return localEndpoint(cfg) != null && cfg.optBoolean("lan_ok", true) && System.currentTimeMillis() >= localFailUntil
    }

    /** Decide the profile now. Runs on the single tunnel thread. */
    fun evaluate(ctx: Context) {
        if (!enabled(ctx)) { down(ctx); return }
        readAlwaysOn(ctx)
        if (!auto(ctx)) { home = null; apply(ctx, AWAY); bounceIfStale(ctx); HomeTunnelWatch.refresh(ctx); return }
        val h = atHome(ctx)
        if (h != null) home = h
        when (h) {
            true -> when {
                !keepUpAtHome(ctx) -> { down(ctx); paused = null }
                localUsable(ctx) -> { apply(ctx, LOCAL); checkLocal(ctx) }
                else -> { apply(ctx, AWAY); bounceIfStale(ctx) }     // Local network mode not possible: up anyway, through the router
            }
            false -> { apply(ctx, AWAY); bounceIfStale(ctx) }
            // no network yet (e.g. at boot): bring it up so Always-on / lockdown are satisfied; a network change re-decides
            null -> if (!isUp() && keepUpAtHome(ctx)) apply(ctx, AWAY)
        }
        HomeTunnelWatch.refresh(ctx)
    }

    /** Local network mode that never shook hands (the PC's firewall, a guest Wi-Fi that keeps devices apart): go through
     *  the router instead for a while, still with the tunnel up. */
    private fun checkLocal(ctx: Context) {
        if (mode != LOCAL || !isUp()) return
        val now = System.currentTimeMillis()
        if (handshake(ctx) <= 0L && appliedAt > 0 && now - appliedAt > LOCAL_GRACE_MS) {
            localFailUntil = now + LOCAL_RETRY_MS
            apply(ctx, AWAY)
        }
    }

    /** The home's internet address can change (no dynamic-DNS name): if home has not answered for 3 minutes, apply the
     *  config again, which looks the address up again. At most every 5 minutes. */
    private fun bounceIfStale(ctx: Context) {
        if (!isUp() || mode != AWAY) return
        val now = System.currentTimeMillis()
        val hs = handshake(ctx)
        val since = if (hs > 0) hs else upSince
        if (since > 0 && now - since > 180_000 && now - lastBounce > 300_000) {
            lastBounce = now
            appliedKey = null; apply(ctx, AWAY)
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
            if (caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) continue      // never ask through the tunnel
            if (!caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)) continue
            any = true
            if (caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)) continue
            if (IPV4.matches(ip) && probe(n, ip)) return true
        }
        return if (any) false else null
    }

    /** GET /api/health on [ip]:8080, on THAT network (Network.socketFactory binds the socket to the Wi-Fi network, so
     *  the tunnel can't answer for it), within 800 ms in total. A plain socket on purpose: it is a reachability check
     *  that carries nothing private, and works whatever the app's cleartext-HTTP policy is. Security Center is the VPN
     *  app, so Android lets this through even under "Block connections without VPN". */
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

    // ------------------------------------------------------------------ the phone's own hotspot / USB tethering
    private val TETHER_IF = Regex("""^(swlan|ap|softap|wlan|rndis|usb|ncm|bt-pan|eth)\d*$""")

    /** Subnets the phone itself is handing out (hotspot, USB/Bluetooth tethering): interfaces with a private IPv4 address
     *  that are not one of the phone's own networks. No permission needed (NetworkInterface addresses). */
    @Suppress("DEPRECATION")
    private fun hotspotSubnets(ctx: Context): List<String> = try {
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        val own = cm?.allNetworks?.mapNotNull { cm.getLinkProperties(it)?.interfaceName }?.toSet() ?: emptySet()
        NetworkInterface.getNetworkInterfaces()?.toList().orEmpty()
            .filter { i -> try { i.isUp && !i.isLoopback && i.name !in own && TETHER_IF.matches(i.name) } catch (_: Exception) { false } }
            .flatMap { i -> i.interfaceAddresses.orEmpty() }
            .filter { a -> a.address is Inet4Address && a.address.isSiteLocalAddress }
            .mapNotNull { a -> TunnelRoutes.normalize("${a.address.hostAddress}/${a.networkPrefixLength}") }
            .distinct()
    } catch (_: Throwable) { emptyList() }

    // ------------------------------------------------------------------ status for Flutter
    fun status(ctx: Context): Map<String, Any?> {
        val cfg = cfgJson(ctx)
        val st = stats(ctx)
        val up = isUp()
        val live = readAlwaysOn(ctx)
        val p = prefs(ctx)
        val seen = p.contains("ao")
        val running = if (up) mode else null
        val directNow = running != null && effectiveDirect(ctx, running)
        val allowed = if (running != null) allowedFor(cfg, directNow, running) else ""
        val hotspot = hotspotSubnets(ctx).map { mapOf("subnet" to it, "direct" to (running == null || TunnelRoutes.direct(allowed, it))) }
        return mapOf(
            "available" to true,
            "enrolled" to enrolled(ctx), "enabled" to enabled(ctx), "auto" to auto(ctx),
            "home_off" to homeOff(ctx), "direct" to direct(ctx), "direct_now" to directNow,
            "up" to up, "mode" to running, "home" to home, "paused" to paused,
            "consent" to (VpnService.prepare(ctx) == null),
            "handshake_ms" to (st?.first ?: 0L), "rx" to (st?.second ?: 0L), "tx" to (st?.third ?: 0L),
            "up_since_ms" to upSince,
            "address" to cfg.optString("address"), "endpoint" to cfg.optString("endpoint"),
            "local_endpoint" to (localEndpoint(cfg) ?: ""), "lan_ok" to cfg.optBoolean("lan_ok", true),
            "local_fallback" to (System.currentTimeMillis() < localFailUntil),
            "always_on" to (if (seen) p.getBoolean("ao", false) else null),
            "lockdown" to (if (p.contains("ld")) p.getBoolean("ld", false) else null),
            "always_on_live" to live, "always_on_seen_ms" to p.getLong("ao_ms", 0L),
            "hotspot" to hotspot,
        )
    }

    /** One line for the watcher's notification. */
    fun summary(ctx: Context): String = when {
        isUp() && mode == LOCAL -> "Local network mode: straight to the home PC over Wi-Fi"
        isUp() -> "Away: connected through home"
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
