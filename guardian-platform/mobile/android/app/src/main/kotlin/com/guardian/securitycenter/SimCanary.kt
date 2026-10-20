package com.guardian.securitycenter

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.telephony.PhoneStateListener
import android.telephony.ServiceState
import android.telephony.SubscriptionManager
import android.telephony.TelephonyCallback
import android.telephony.TelephonyManager
import androidx.core.content.ContextCompat
import org.json.JSONObject
import kotlin.concurrent.thread

/**
 * Area 3, phone side: the SIM-swap canary. A thief who moves the person's number to another phone makes this
 * one lose service, usually while it still sits on home Wi-Fi, and the person notices hours later when the
 * bank codes have already gone elsewhere. So, once the person turns it on in Settings:
 *
 *   - the active subscriptions (id + carrier name; the ICCID is not readable on Android 10+) are compared
 *     with a baseline whenever Android says they changed → "Did you just change your SIM?" + `account/sim changed`;
 *   - out of service for more than 60 s while Wi-Fi is connected → the same question + `lost_service, had_wifi`;
 *   - back in service after that → `restored`.
 *
 * Airplane mode (power off) is the person's own doing and is ignored. Needs READ_PHONE_STATE. Lives in the
 * app process: MainActivity and MessageWatch both call [start], which is idempotent.
 */
object SimCanary {
    private const val PREFS = "sc_sim"
    private const val LOST_AFTER_MS = 61_000L
    private val handler = Handler(Looper.getMainLooper())
    private var app: Context? = null
    private var subs: SubscriptionManager.OnSubscriptionsChangedListener? = null
    private var callback: Any? = null
    private var outSince = 0L

    private fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, 0)
    fun enabled(ctx: Context): Boolean = prefs(ctx).getBoolean("on", false)
    fun permitted(ctx: Context): Boolean =
        ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_PHONE_STATE) == PackageManager.PERMISSION_GRANTED

    fun setEnabled(ctx: Context, on: Boolean) {
        prefs(ctx).edit().putBoolean("on", on).apply()
        if (on) start(ctx) else stop()
    }

    /** Register the listeners once. Safe to call often; does nothing when off, not permitted, or already running. */
    @Synchronized
    fun start(ctx: Context) {
        val a = ctx.applicationContext
        if (!enabled(a) || !permitted(a) || subs != null) return
        app = a
        try {
            val sm = a.getSystemService(SubscriptionManager::class.java) ?: return
            val l = object : SubscriptionManager.OnSubscriptionsChangedListener() {
                override fun onSubscriptionsChanged() { checkSims(a) }
            }
            if (Build.VERSION.SDK_INT >= 30) {
                sm.addOnSubscriptionsChangedListener(a.mainExecutor, l)
            } else {
                @Suppress("DEPRECATION")
                sm.addOnSubscriptionsChangedListener(l)
            }
            subs = l
            val tm = a.getSystemService(TelephonyManager::class.java) ?: return
            if (Build.VERSION.SDK_INT >= 31) {
                val c = object : TelephonyCallback(), TelephonyCallback.ServiceStateListener {
                    override fun onServiceStateChanged(s: ServiceState) { onService(a, s.state) }
                }
                tm.registerTelephonyCallback(a.mainExecutor, c)
                callback = c
            } else {
                handler.post {
                    @Suppress("DEPRECATION")
                    val c = object : PhoneStateListener() {
                        @Deprecated("Deprecated in Java")
                        override fun onServiceStateChanged(s: ServiceState?) { onService(a, s?.state ?: ServiceState.STATE_IN_SERVICE) }
                    }
                    @Suppress("DEPRECATION")
                    tm.listen(c, PhoneStateListener.LISTEN_SERVICE_STATE)
                    callback = c
                }
            }
            checkSims(a)
        } catch (_: SecurityException) { subs = null } catch (_: Exception) { subs = null }
    }

    @Synchronized
    fun stop() {
        val a = app ?: return
        try {
            subs?.let { a.getSystemService(SubscriptionManager::class.java)?.removeOnSubscriptionsChangedListener(it) }
            val tm = a.getSystemService(TelephonyManager::class.java)
            val c = callback
            if (Build.VERSION.SDK_INT >= 31 && c is TelephonyCallback) {
                tm?.unregisterTelephonyCallback(c)
            } else if (c is PhoneStateListener) {
                @Suppress("DEPRECATION")
                tm?.listen(c, PhoneStateListener.LISTEN_NONE)
            }
        } catch (_: Exception) { }
        subs = null; callback = null; outSince = 0
        handler.removeCallbacks(lostCheck)
    }

    /** The SIMs' identity, sorted so two looks at the same SIMs compare equal: subscription id, the carrier's numeric
     *  id and network code (MCC/MNC) and the card slot. Never the display name: it changes on its own, for example
     *  "T-Mobile" becomes "T-Mobile Wi-Fi Calling" when Wi-Fi calling switches on, which raised a false SIM alert. */
    private fun fingerprint(ctx: Context): Pair<Set<String>, String>? {
        val sm = ctx.getSystemService(SubscriptionManager::class.java) ?: return null
        val list = try { sm.activeSubscriptionInfoList } catch (_: SecurityException) { return null } ?: emptyList()
        val set = list.map { "${it.subscriptionId}:${it.carrierId}:${it.mccString ?: ""}${it.mncString ?: ""}:${it.cardId}" }.toSortedSet()
        return Pair(set, list.firstOrNull()?.carrierName?.toString() ?: "")
    }

    @Synchronized
    private fun checkSims(ctx: Context) {
        val (now, carrier) = fingerprint(ctx) ?: return
        val p = prefs(ctx)
        // baseline v2 = the identity fingerprint above; an older name-based baseline is re-seeded quietly, never alerted on
        val base = if (p.getInt("baseline_v", 1) >= 2) p.getStringSet("baseline", null) else null
        p.edit().putStringSet("baseline", HashSet(now)).putInt("baseline_v", 2).apply()
        if (base == null || base == now) return
        PhoneAlerts.notify(ctx, 4310, "Did you just change your SIM?",
            "This phone's SIM or carrier just changed. If you did not do this, someone may be moving your number: call your carrier now from another phone. Your circle has been told.")
        thread { try { PhoneAlerts.post(ctx, "/api/f/account/sim", JSONObject().put("state", "changed").put("carrier", carrier)) } catch (_: Throwable) { } }
    }

    private fun onService(ctx: Context, state: Int) {
        when (state) {
            ServiceState.STATE_IN_SERVICE -> {
                outSince = 0; handler.removeCallbacks(lostCheck)
                if (prefs(ctx).getBoolean("lost", false)) {
                    prefs(ctx).edit().putBoolean("lost", false).apply()
                    thread { try { PhoneAlerts.post(ctx, "/api/f/account/sim", JSONObject().put("state", "restored")) } catch (_: Throwable) { } }
                }
            }
            ServiceState.STATE_OUT_OF_SERVICE, ServiceState.STATE_EMERGENCY_ONLY -> {
                if (outSince == 0L) { outSince = System.currentTimeMillis(); handler.postDelayed(lostCheck, LOST_AFTER_MS) }
            }
            else -> { outSince = 0; handler.removeCallbacks(lostCheck) }      // POWER_OFF: airplane mode, the person's choice
        }
    }

    private val lostCheck = Runnable {
        val ctx = app ?: return@Runnable
        if (outSince == 0L || System.currentTimeMillis() - outSince < LOST_AFTER_MS - 1000) return@Runnable
        if (!onWifi(ctx) || prefs(ctx).getBoolean("lost", false)) return@Runnable
        prefs(ctx).edit().putBoolean("lost", true).apply()
        PhoneAlerts.notify(ctx, 4311, "Did you just change your SIM?",
            "This phone lost its mobile service while still on Wi-Fi. That is how a SIM swap looks. If you did not do anything, call your carrier now from another phone. Your circle has been told.")
        thread { try { PhoneAlerts.post(ctx, "/api/f/account/sim", JSONObject().put("state", "lost_service").put("had_wifi", true)) } catch (_: Throwable) { } }
    }

    private fun onWifi(ctx: Context): Boolean = try {
        val cm = ctx.getSystemService(ConnectivityManager::class.java)
        cm?.getNetworkCapabilities(cm.activeNetwork)?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true
    } catch (_: Exception) { false }
}
