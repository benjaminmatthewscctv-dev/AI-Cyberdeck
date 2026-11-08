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
import com.wireguard.config.Interface
import com.wireguard.config.Peer
import com.wireguard.crypto.Key
import com.wireguard.crypto.KeyPair
import org.json.JSONArray
import org.json.JSONObject
import java.net.Inet4Address
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.net.Socket
import java.security.KeyStore
import java.util.concurrent.Executors
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Part 6 — "Home protection when away": Guardian's own WireGuard tunnel to the home PC, built on the official
 * WireGuard Android library (GoBackend, the audited wireguard-go).
 *
 * The phone's internet must never depend on the home PC being on:
 *  * Split tunnel (default, "direct" on): only Guardian's service subnet (10.66.66.0/24: the scam-filtering DNS and the
 *    API at 10.66.66.1, plus guardian_lan_ip/32 when away) goes through WireGuard; all other traffic goes straight out
 *    over the phone's own Wi-Fi / mobile data.
 *  * DNS: 10.66.66.1 first, then Quad9 (9.9.9.9, 149.112.112.112) outside the tunnel, so names still resolve if the
 *    home PC stops answering mid-session (and Quad9 still refuses known malicious domains).
 *  * Watchdog: every tick, a TCP connect to 10.66.66.1:8080 through the tunnel. Two misses in a row (or no handshake
 *    at all after the start-up grace) stands the tunnel down into standby; retries back off 1, 2, 5, then 10 minutes,
 *    and a retry always runs the split tunnel so the internet stays direct while it finds out.
 *  * "Block connections without VPN" (lockdown): Android then blocks every app's traffic that is not routed into the
 *    VPN (AOSP netd: the lockdown rule comes before the split-tunnel and local-network rules), so a split tunnel would
 *    leave NO internet and the tunnel can't stand down. Under lockdown the full tunnel is used and the phone's
 *    internet depends on the home PC; the app says so (notification + the Away-from-home screen).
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
    private const val LOCAL_GRACE_MS = 12_000L
    private const val LOCAL_RETRY_MS = 10 * 60_000L
    private const val AWAY_VERIFY_MS = 15_000L
    /** Standby before the next try, by how many tries in a row found the home PC not answering. */
    private val STANDBY_STEPS_MS = longArrayOf(60_000L, 2 * 60_000L, 5 * 60_000L, 10 * 60_000L)
    /** Outside the tunnel, after Guardian: Quad9 (refuses known malicious domains). */
    private val FALLBACK_DNS = listOf("9.9.9.9", "149.112.112.112")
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
    /** Away tunnel found the home PC not answering: rest in fail-open standby until this time. */
    @Volatile private var awayStandbyUntil = 0L
    /** Tries in a row that found the home PC not answering (0 = healthy); drives the backoff and the split-tunnel probe. */
    @Volatile private var standbyCount = 0
    /** Health checks in a row that missed, while the tunnel had been working. */
    @Volatile private var failStreak = 0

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
        appliedKey = null; localFailUntil = 0L; awayStandbyUntil = 0L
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

    /** AllowedIPs for a profile.
     *  When [direct] is true (the split tunnel): only Guardian's service subnet (10.66.66.0/24), its DNS and, away, the
     *  home PC's own LAN address go into the tunnel; everything else (including the fallback DNS) goes straight out. */
    private fun allowedFor(cfg: JSONObject, direct: Boolean, profile: String = AWAY): String {
        if (!direct) return cfg.optString("allowed_ips").ifBlank { TunnelRoutes.FULL }
        val lanIp = cfg.optString("guardian_lan_ip").trim().takeIf { profile != LOCAL && IPV4.matches(it) }
        val keep = listOfNotNull(
            TunnelRoutes.subnet24(cfg.optString("address")) ?: TunnelRoutes.TUNNEL_SUBNET,
            cfg.optString("dns").split(',').map { it.trim() }.firstOrNull { IPV4.matches(it) }?.let { "$it/32" },
            lanIp?.let { "$it/32" }
        )
        return TunnelRoutes.serviceOnlyIps(keep)
    }

    /** Guardian's resolver first; with the split tunnel also [FALLBACK_DNS] (outside the tunnel), so lookups keep
     *  working if the home PC stops answering. A full tunnel sends every address home, so a fallback there would only
     *  go through the same dead tunnel and is left out. */
    private fun dnsServersFor(cfg: JSONObject, direct: Boolean): String {
        val base = cfg.optString("dns").split(',').map { it.trim() }.filter { it.isNotEmpty() }.ifEmpty { listOf("10.66.66.1") }
        return (if (direct) base + FALLBACK_DNS else base).distinct().joinToString(", ")
    }

    /** (config, fingerprint) for [profile]; the fingerprint holds no key material. */
    private fun build(kp: KeyPair, cfg: JSONObject, psk: String, profile: String, direct: Boolean): Pair<Config, String>? = try {
        val endpoint = if (profile == LOCAL) localEndpoint(cfg) ?: throw IllegalStateException("no local endpoint")
                       else endpointWithPort(cfg.optString("endpoint"))
        val allowed = allowedFor(cfg, direct, profile)
        val dnsList = dnsServersFor(cfg, direct)
        val iface = Interface.Builder().setKeyPair(kp).parseAddresses(cfg.optString("address"))
        if (dnsList.isNotBlank()) iface.parseDnsServers(dnsList)
        val peer = Peer.Builder().parsePublicKey(cfg.optString("server_public_key"))
            .parseAllowedIPs(allowed).parseEndpoint(endpoint)
            .setPersistentKeepalive(cfg.optInt("keepalive", 25).coerceIn(0, 600))
        if (psk.isNotBlank()) peer.parsePreSharedKey(psk)
        Config.Builder().setInterface(iface.build()).addPeer(peer.build()).build() to "$profile|$endpoint|$allowed|$dnsList"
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
    private fun readAlwaysOn(ctx: Context): Boolean {
        if (Build.VERSION.SDK_INT < 29) return false
        val b = backend ?: return false
        return try {
            val ao = b.isAlwaysOn; val ld = b.isLockdownEnabled
            prefs(ctx).edit().putBoolean("ao", ao).putBoolean("ld", ld).putLong("ao_ms", System.currentTimeMillis()).apply()
            true
        } catch (_: Throwable) { false }
    }

    private fun alwaysOnSeen(ctx: Context) = prefs(ctx).getBoolean("ao", false)
    private fun lockdownSeen(ctx: Context) = prefs(ctx).getBoolean("ld", false)

    /** Split tunnel when "direct" is on, and always while retrying after a standby (so finding out whether home is
     *  back never takes the internet with it). Never under lockdown, where a split tunnel means no internet at all. */
    private fun directFor(ctx: Context) = (direct(ctx) || standbyCount > 0) && !lockdownSeen(ctx)

    /** Lockdown makes this phone's internet depend on the home PC: say so, at most once a week. */
    private fun warnLockdown(ctx: Context) {
        if (!lockdownSeen(ctx)) return
        val p = prefs(ctx); val now = System.currentTimeMillis()
        if (now - p.getLong("ld_warned", 0L) < 7 * 86_400_000L) return
        p.edit().putLong("ld_warned", now).apply()
        PhoneAlerts.notify(ctx, 7304, "This phone's internet depends on your home PC",
            "\"Block connections without VPN\" is on for Security Center, so if the home PC is off this phone has no internet. " +
            "To avoid that, keep Always-on VPN but turn off Block connections without VPN: Settings → Connections → " +
            "More connection settings → VPN → Security Center ⚙.")
    }

    // ------------------------------------------------------------------ switches
    fun setEnabled(ctx: Context, on: Boolean) {
        prefs(ctx).edit().putBoolean("enabled", on).apply()
        paused = null; localFailUntil = 0L; awayStandbyUntil = 0L; standbyCount = 0; failStreak = 0
        if (on) HomeTunnelWatch.start(ctx) else { down(ctx); HomeTunnelWatch.stop(ctx) }
    }

    fun setAuto(ctx: Context, on: Boolean) { prefs(ctx).edit().putBoolean("auto", on).apply(); awayStandbyUntil = 0L; evaluate(ctx) }
    fun setHomeOff(ctx: Context, on: Boolean) { prefs(ctx).edit().putBoolean("home_off", on).apply(); evaluate(ctx) }
    fun setDirect(ctx: Context, on: Boolean) { prefs(ctx).edit().putBoolean("direct", on).apply(); evaluate(ctx) }

    /** "Remove this phone": the tunnel goes down and every key and setting is wiped from this phone. */
    fun forget(ctx: Context) {
        setEnabled(ctx, false)
        prefs(ctx).edit().clear().apply()
        try { KeyStore.getInstance("AndroidKeyStore").apply { load(null) }.deleteEntry(KEY_ALIAS) } catch (_: Exception) { }
        home = null; paused = null; mode = null; appliedKey = null; localFailUntil = 0L; awayStandbyUntil = 0L
        standbyCount = 0; failStreak = 0
    }

    private fun apply(ctx: Context, profile: String): Boolean {
        if (VpnService.prepare(ctx) != null) {
            paused = "consent"
            val now = System.currentTimeMillis()
            if (now - lastConsentNote > 6 * 3600_000L) {
                lastConsentNote = now
                PhoneAlerts.notify(ctx, 7302, "Home protection when away is paused",
                    "Another VPN app is on, or Android needs your OK again. Open Security Center → Protect → Away from home to turn it back on.")
            }
            return false
        }
        val d0 = directFor(ctx)
        val (cfg, key) = config(ctx, profile, d0) ?: run { paused = "error"; return false }
        if (isUp() && key == appliedKey) { mode = profile; paused = null; return true }
        return try {
            backend(ctx).setState(GuardianTunnel, Tunnel.State.UP, cfg)
            val now = System.currentTimeMillis()
            appliedKey = key; appliedAt = now; upSince = now; mode = profile; paused = null; failStreak = 0
            // now that the service runs, Android says whether lockdown is on; if that changes the routes, apply once more
            if (readAlwaysOn(ctx) && directFor(ctx) != d0) return apply(ctx, profile)
            val grace = if (profile == LOCAL) LOCAL_GRACE_MS else AWAY_VERIFY_MS
            main.postDelayed({ evaluateAsync(ctx) }, grace + 2_000L)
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

    private fun keepUpAtHome(ctx: Context) = !homeOff(ctx) || alwaysOnSeen(ctx)

    private fun localUsable(ctx: Context): Boolean {
        val cfg = cfgJson(ctx)
        return localEndpoint(cfg) != null && cfg.optBoolean("lan_ok", true) && System.currentTimeMillis() >= localFailUntil
    }

    /** Decide the profile now. Runs on the single tunnel thread. */
    fun evaluate(ctx: Context) {
        if (!enabled(ctx)) { down(ctx); return }
        readAlwaysOn(ctx)
        warnLockdown(ctx)
        val now = System.currentTimeMillis()
        if (!auto(ctx)) {
            home = null
            if (now < awayStandbyUntil && !lockdownSeen(ctx)) { down(ctx); paused = "error"; HomeTunnelWatch.refresh(ctx); return }
            apply(ctx, AWAY); checkAway(ctx); HomeTunnelWatch.refresh(ctx); return
        }
        val h = atHome(ctx)
        if (h != null) home = h
        when (h) {
            true -> {
                awayStandbyUntil = 0L
                when {
                    !keepUpAtHome(ctx) -> { down(ctx); paused = null }
                    localUsable(ctx) -> { apply(ctx, LOCAL); checkLocal(ctx) }
                    else -> { apply(ctx, AWAY); checkAway(ctx) }
                }
            }
            false -> {
                if (now < awayStandbyUntil && !lockdownSeen(ctx)) {
                    down(ctx); paused = "error"
                } else {
                    apply(ctx, AWAY); checkAway(ctx)
                }
            }
            null -> {
                if (!lockdownSeen(ctx)) { down(ctx); paused = null }
                else if (!isUp() && keepUpAtHome(ctx)) apply(ctx, AWAY)
            }
        }
        HomeTunnelWatch.refresh(ctx)
    }

    /** Quick TCP/HTTP check against the tunnel server 10.66.66.1:8080 to confirm the tunnel is passing traffic. */
    private fun tunnelServerReachable(): Boolean = try {
        Socket().use { s ->
            s.connect(InetSocketAddress("10.66.66.1", HEALTH_PORT), 900)
            true
        }
    } catch (_: Exception) { false }

    /** One health check of the running tunnel. True = keep going; false = it has failed (two misses in a row after
     *  it had worked, or no handshake at all once the start-up [grace] is over). A recent handshake alone doesn't
     *  count: it stays "recent" for minutes after the home PC dies. */
    private fun tunnelFailed(ctx: Context, grace: Long): Boolean {
        val now = System.currentTimeMillis()
        if (tunnelServerReachable()) {
            failStreak = 0
            if (standbyCount > 0) { standbyCount = 0; main.post { evaluateAsync(ctx) } }   // home is back: user's own routes again
            return false
        }
        if (appliedAt > 0 && now - appliedAt < grace) return false                        // still starting up
        if (handshake(ctx) > 0L && ++failStreak < 2) return false                         // one miss: look again next tick
        failStreak = 0
        return true
    }

    /** Local network mode that stopped (or never started) answering: switch to AWAY through the router. */
    private fun checkLocal(ctx: Context) {
        if (mode != LOCAL || !isUp()) return
        if (!tunnelFailed(ctx, LOCAL_GRACE_MS)) return
        localFailUntil = System.currentTimeMillis() + LOCAL_RETRY_MS
        apply(ctx, AWAY)
    }

    /** Away watchdog: when the home PC isn't answering, stand the tunnel down so the phone's internet is untouched,
     *  and try again after a backoff ([STANDBY_STEPS_MS]). Under lockdown the tunnel can't stand down (that would cut
     *  the internet too), so it is only re-dialled now and then. */
    private fun checkAway(ctx: Context) {
        if (!isUp() || mode != AWAY) return
        if (!tunnelFailed(ctx, AWAY_VERIFY_MS)) { awayStandbyUntil = 0L; paused = null; return }
        val now = System.currentTimeMillis()
        if (!lockdownSeen(ctx)) {
            awayStandbyUntil = now + STANDBY_STEPS_MS[standbyCount.coerceAtMost(STANDBY_STEPS_MS.size - 1)]
            standbyCount++
            down(ctx)
            paused = "error"
        } else if (now - lastBounce > 180_000L) {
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
        val directNow = running != null && directFor(ctx)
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
            "pc_dependent" to lockdownSeen(ctx),
            "standby_until_ms" to (if (paused == "error") awayStandbyUntil else 0L),
            "hotspot" to hotspot,
        )
    }

    /** One line for the watcher's notification. */
    fun summary(ctx: Context): String = when {
        isUp() -> (if (mode == LOCAL) "At home" else "Away") +
            (if (directFor(ctx)) ": scam shield on, internet direct" else ": all traffic through home")
        paused == "consent" -> "Paused: another VPN app is on"
        paused == "error" -> "Home PC not answering: internet is direct, trying again soon"
        home == true -> "At home: scam shield on standby"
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
        override fun run() { HomeTunnel.evaluateAsync(applicationContext); main.postDelayed(this, 30_000) }
    }

    override fun onBind(intent: Intent?): IBinder? = null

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
                main.removeCallbacks(evaluate); main.postDelayed(evaluate, 1200)
            }
            override fun onAvailable(n: Network) = changed(n, "new")
            override fun onLost(n: Network) = changed(n, null)
            override fun onCapabilitiesChanged(n: Network, caps: NetworkCapabilities) {
                changed(n, "${caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)}${caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)}" +
                    "${caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR)}${caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)}")
            }
        }
        try { cm.registerNetworkCallback(NetworkRequest.Builder().addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET).build(), c); cb = c } catch (_: Exception) { }
        main.postDelayed(tick, 30_000)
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
