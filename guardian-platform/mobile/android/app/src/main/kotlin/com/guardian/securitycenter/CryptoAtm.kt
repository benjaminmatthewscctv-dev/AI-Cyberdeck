package com.guardian.securitycenter

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.location.Location
import android.location.LocationManager
import android.os.Build
import android.telephony.TelephonyCallback
import android.telephony.TelephonyManager
import androidx.core.content.ContextCompat
import org.json.JSONArray
import org.json.JSONObject
import kotlin.concurrent.thread

/**
 * Part 3 #3: "Warn me near crypto ATMs". Scammers keep a person on the phone and walk them to a Bitcoin machine.
 * Once the person turns it on in Settings (coarse location permission), the phone looks at its rough location
 * ONLY while a call is active — when a call starts (telephony callback, if the phone-state permission is held)
 * and on MessageWatch's 5-minute tick — and compares it with a list of machines. Within 100 m during a call →
 * `money/event {kind: crypto_atm_nearby, call_active: true}` (the node escalates and arms the payment pause for
 * 24 h) and a local warning. No location ever leaves the phone; the event carries no coordinates.
 *
 * Machine list: `atm_locations` / `atm_operators` entries with lat/lng from the node's money templates when it
 * sends them, otherwise the bundled STARTER list below for Huntsville / Madison, AL.
 */
object CryptoAtm {
    private const val PREFS = "sc_atm"
    private const val RADIUS_M = 100f
    private const val COOLDOWN_MS = 30 * 60_000L

    class Place(val name: String, val lat: Double, val lng: Double)

    /**
     * STARTER LIST — approximate coordinates of well-known public retail spots in Huntsville / Madison, AL where
     * crypto kiosks are commonly hosted (gas stations, convenience and grocery stores near these centres). It is a
     * seed for the user's area, not a verified survey: the node's `atm_locations` replaces it as soon as one is
     * published, and the family should edit it on the dashboard. Operators the contract names: Bitcoin Depot,
     * Coinhub, CoinFlip, Athena, Bitstop.
     */
    val STARTER: List<Place> = listOf(
        Place("Bitcoin kiosk area · University Dr W, Huntsville (approx.)", 34.7420, -86.6460),
        Place("Bitcoin kiosk area · Memorial Pkwy NW near Mastin Lake Rd, Huntsville (approx.)", 34.7700, -86.5900),
        Place("Bitcoin kiosk area · Memorial Pkwy SW near Drake Ave, Huntsville (approx.)", 34.7000, -86.5890),
        Place("Bitcoin kiosk area · Jordan Lane NW, Huntsville (approx.)", 34.7450, -86.6230),
        Place("Bitcoin kiosk area · Governors Dr SW, Huntsville (approx.)", 34.7240, -86.5700),
        Place("Bitcoin kiosk area · US-72 W near Hughes Rd, Madison (approx.)", 34.7400, -86.7470),
        Place("Bitcoin kiosk area · Madison Blvd near Wall Triana Hwy, Madison (approx.)", 34.6990, -86.7430),
        Place("Bitcoin kiosk area · County Line Rd, Madison (approx.)", 34.7250, -86.7810),
    )

    private fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, 0)
    fun enabled(ctx: Context): Boolean = prefs(ctx).getBoolean("on", false)
    fun permitted(ctx: Context): Boolean =
        ContextCompat.checkSelfPermission(ctx, Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED ||
        ContextCompat.checkSelfPermission(ctx, Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED

    fun setEnabled(ctx: Context, on: Boolean) {
        prefs(ctx).edit().putBoolean("on", on).apply()
        if (on) start(ctx) else stop()
    }

    private var callback: Any? = null
    private var app: Context? = null

    /** Register the call-state callback once (needs READ_PHONE_STATE; without it the 5-minute tick still works). */
    @Synchronized
    fun start(ctx: Context) {
        val a = ctx.applicationContext
        if (!enabled(a) || !permitted(a) || callback != null) return
        app = a
        if (ContextCompat.checkSelfPermission(a, Manifest.permission.READ_PHONE_STATE) != PackageManager.PERMISSION_GRANTED) return
        try {
            val tm = a.getSystemService(TelephonyManager::class.java) ?: return
            if (Build.VERSION.SDK_INT >= 31) {
                val c = object : TelephonyCallback(), TelephonyCallback.CallStateListener {
                    override fun onCallStateChanged(state: Int) { if (state == TelephonyManager.CALL_STATE_OFFHOOK) thread { check(a) } }
                }
                tm.registerTelephonyCallback(a.mainExecutor, c)
                callback = c
            } else {
                @Suppress("DEPRECATION")
                val c = object : android.telephony.PhoneStateListener() {
                    @Deprecated("Deprecated in Java")
                    override fun onCallStateChanged(state: Int, phoneNumber: String?) { if (state == TelephonyManager.CALL_STATE_OFFHOOK) thread { check(a) } }
                }
                @Suppress("DEPRECATION")
                tm.listen(c, android.telephony.PhoneStateListener.LISTEN_CALL_STATE)
                callback = c
            }
        } catch (_: Exception) { callback = null }
    }

    @Synchronized
    fun stop() {
        val a = app ?: return
        try {
            val tm = a.getSystemService(TelephonyManager::class.java)
            val c = callback
            if (Build.VERSION.SDK_INT >= 31 && c is TelephonyCallback) tm?.unregisterTelephonyCallback(c)
            else if (c is android.telephony.PhoneStateListener) { @Suppress("DEPRECATION") tm?.listen(c, android.telephony.PhoneStateListener.LISTEN_NONE) }
        } catch (_: Exception) { }
        callback = null
    }

    /** The machine list: the node's, when it sent coordinates, else the starter list. */
    fun places(ctx: Context): List<Place> {
        val raw = ctx.getSharedPreferences("sc_money", 0).getString("templates", null)
        if (!raw.isNullOrBlank()) {
            try {
                val j = JSONObject(raw)
                val arr = (j.opt("atm_locations") ?: j.opt("atm_places") ?: j.opt("atm_operators")) as? JSONArray
                if (arr != null) {
                    val out = ArrayList<Place>()
                    for (i in 0 until arr.length()) {
                        val o = arr.optJSONObject(i) ?: continue
                        val lat = o.optDouble("lat", Double.NaN); val lng = o.optDouble("lng", o.optDouble("lon", Double.NaN))
                        if (!lat.isNaN() && !lng.isNaN()) out.add(Place(o.optString("name", o.optString("operator", "Crypto ATM")), lat, lng))
                    }
                    if (out.isNotEmpty()) return out
                }
            } catch (_: Exception) { }
        }
        return STARTER
    }

    /** Last known coarse location from the network or passive provider; null when none or not permitted. */
    private fun location(ctx: Context): Location? {
        if (!permitted(ctx)) return null
        return try {
            val lm = ctx.getSystemService(LocationManager::class.java) ?: return null
            listOf(LocationManager.NETWORK_PROVIDER, LocationManager.PASSIVE_PROVIDER, LocationManager.GPS_PROVIDER)
                .mapNotNull { p -> try { if (lm.isProviderEnabled(p)) lm.getLastKnownLocation(p) else null } catch (_: Exception) { null } }
                .filter { System.currentTimeMillis() - it.time < 10 * 60_000 }
                .maxByOrNull { it.time }
        } catch (_: SecurityException) { null } catch (_: Exception) { null }
    }

    /** Pure: the nearest place within [RADIUS_M] of (lat, lng), or null. */
    fun nearest(lat: Double, lng: Double, list: List<Place>): Place? {
        val out = FloatArray(1)
        var best: Place? = null; var bestD = Float.MAX_VALUE
        for (p in list) {
            Location.distanceBetween(lat, lng, p.lat, p.lng, out)
            if (out[0] <= RADIUS_M && out[0] < bestD) { best = p; bestD = out[0] }
        }
        return best
    }

    /** Look now, if on, permitted and a call is active. Safe to call often; one warning per half hour. */
    fun check(ctx: Context) {
        if (!enabled(ctx) || !permitted(ctx) || !CallActive.now(ctx)) return
        val p = prefs(ctx)
        if (System.currentTimeMillis() - p.getLong("last", 0) < COOLDOWN_MS) return
        val loc = location(ctx) ?: return
        val hit = nearest(loc.latitude, loc.longitude, places(ctx)) ?: return
        p.edit().putLong("last", System.currentTimeMillis()).apply()
        PhoneAlerts.notify(ctx, 4320, "Stop: you are at a Bitcoin machine during a call",
            "Nobody honest asks you to put cash into a crypto ATM while they stay on the phone. Hang up and call someone in your circle before you do anything. Payments are paused for a day.")
        try {
            PhoneAlerts.post(ctx, "/api/f/money/event", JSONObject().put("source", "atm").put("app", "phone").put("kind", "crypto_atm_nearby")
                .put("call_active", true).put("operator", hit.name.substringBefore(" ·").take(40)))
        } catch (_: Throwable) { }
    }
}
