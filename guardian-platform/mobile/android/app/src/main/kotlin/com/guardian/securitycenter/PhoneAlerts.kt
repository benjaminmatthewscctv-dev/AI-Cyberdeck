package com.guardian.securitycenter

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

/**
 * Plain-words local notifications for the phone-side watchers (accessibility grants, SIM changes, a child's
 * purchase, a money event, a new app, a crypto ATM), and the GET/POST helpers that reach the person's own node
 * with the phone's link code, the way NodeCheck does for links. All candidate paths (configured servers,
 * WireGuard tunnel 10.66.66.1, and home LAN 192.168.1.32) are tried with sticky path caching, keeping only the
 * addresses this build may use (NodeAddress: a production build never sends plain http to the home network).
 */
object PhoneAlerts {
    private const val CHANNEL = "phone_safety"
    const val EXTRA_KID_CARD = "kid_card"
    /** "purchase" (default) or "pattern" (Part 3 #25): which calm card the child sees. */
    const val EXTRA_KID_CARD_KIND = "kid_card_kind"
    /** The node's own card {title, lines} for a pattern hit, so the child sees exactly what it said. */
    const val EXTRA_KID_CARD_JSON = "kid_card_json"
    /** Part 3 #11: the JSON of an app-install verdict card to show. */
    const val EXTRA_INSTALL_CARD = "install_card"

    @Volatile private var stickyBase: String? = null

    /** The label the node shows for this phone in computer events. */
    fun phoneLabel(): String {
        val m = Build.MODEL ?: "phone"
        val maker = (Build.MANUFACTURER ?: "").replaceFirstChar { it.uppercase() }
        return if (m.startsWith(maker, true) || maker.isEmpty()) m else "$maker $m"
    }

    fun notify(ctx: Context, id: Int, title: String, text: String, openKidCard: Boolean = false, kidCardKind: String = "purchase",
               extras: Map<String, String> = emptyMap()) {
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
        val nm = ctx.getSystemService(NotificationManager::class.java)
        if (nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL, "Phone safety", NotificationManager.IMPORTANCE_HIGH).apply {
                description = "Something changed on this phone that a scammer could be behind."
            })
        }
        val open = Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        if (openKidCard) { open.putExtra(EXTRA_KID_CARD, true); open.putExtra(EXTRA_KID_CARD_KIND, kidCardKind) }
        for ((k, v) in extras) open.putExtra(k, v)
        val pi = PendingIntent.getActivity(ctx, id, open, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        nm.notify(id, NotificationCompat.Builder(ctx, CHANNEL).setSmallIcon(android.R.drawable.stat_sys_warning)
            .setContentTitle(title).setContentText(text).setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setPriority(NotificationCompat.PRIORITY_HIGH).setCategory(NotificationCompat.CATEGORY_ALARM)
            .setAutoCancel(true).setContentIntent(pi).build())
    }

    /** The phone's link token and ordered candidate node addresses from shared_preferences, or null when not linked. */
    private fun link(ctx: Context): Pair<String, List<String>>? {
        val p = ctx.getSharedPreferences("FlutterSharedPreferences", 0)
        val token = p.getString("flutter.token", null)?.takeIf { it.isNotEmpty() } ?: return null
        val servers = LinkedHashSet<String>()
        stickyBase?.let { servers.add(it) }
        p.getString("flutter.servers", null)?.let { raw ->
            val i = raw.indexOf('[')
            if (i >= 0) try { val a = org.json.JSONArray(raw.substring(i)); for (k in 0 until a.length()) servers.add(a.getString(k).trimEnd('/')) } catch (_: Exception) {}
        }
        p.getString("flutter.server", null)?.trimEnd('/')?.takeIf { it.isNotEmpty() }?.let { servers.add(it) }
        if (servers.isEmpty()) return null
        servers.add("http://10.66.66.1:8080")
        servers.add("http://192.168.1.32:8080")
        // Part 9 P1: only addresses this build may use (production: https, plus plain http to the tunnel address and
        // loopback; see NodeAddress and lib/testing_phase.dart)
        val testing = NodeAddress.testingBuild()
        return Pair(token, servers.filter { NodeAddress.allowed(it, testing) })
    }

    /** POST [body] to [path] on the person's node(s). Null when the phone is not linked or nothing answered. */
    fun post(ctx: Context, path: String, body: JSONObject): JSONObject? = send(ctx, "POST", path, body)

    /** GET [path] from the person's node(s). Null when the phone is not linked or nothing answered. */
    fun get(ctx: Context, path: String): JSONObject? = send(ctx, "GET", path, null)

    private fun send(ctx: Context, method: String, path: String, body: JSONObject?): JSONObject? =
        request(ctx, method, path, body)?.takeIf { it.code == 200 }?.json

    /** A node's answer: the HTTP status and its JSON body (an error body too, so its `detail` can be shown). */
    class Reply(val code: Int, val json: JSONObject)

    /** Like [post]/[get] but keeps the status and the error body. Null when the phone is not linked or nothing answered. */
    fun request(ctx: Context, method: String, path: String, body: JSONObject?): Reply? {
        val (token, servers) = link(ctx) ?: return null
        for (base in servers) {
            val c = try { URL("$base$path").openConnection() as HttpURLConnection } catch (_: Exception) { continue }
            try {
                c.requestMethod = method; c.connectTimeout = 1800; c.readTimeout = 6000
                c.setRequestProperty("content-type", "application/json"); c.setRequestProperty("authorization", "Bearer $token")
                if (body != null) { c.doOutput = true; c.outputStream.use { it.write(body.toString().toByteArray()) } }
                val code = c.responseCode
                if (code in 502..504) continue
                val text = (if (code < 400) c.inputStream else c.errorStream)?.bufferedReader()?.readText() ?: ""
                stickyBase = base
                if (code == 200 && text.isNotBlank() && !text.trim().startsWith("{")) return Reply(code, JSONObject().put("value", text))
                val json = try { if (text.trim().startsWith("{")) JSONObject(text) else JSONObject() } catch (_: Exception) { if (code == 200) continue else JSONObject() }
                return Reply(code, json)
            } catch (_: Exception) { continue } finally { c.disconnect() }
        }
        return null
    }
}

/** Is a phone or internet call going on right now? AudioManager needs no permission; telephony is used when allowed. */
object CallActive {
    fun now(ctx: Context): Boolean {
        try {
            val am = ctx.getSystemService(android.media.AudioManager::class.java)
            if (am != null && (am.mode == android.media.AudioManager.MODE_IN_CALL || am.mode == android.media.AudioManager.MODE_IN_COMMUNICATION)) return true
        } catch (_: Exception) { }
        try {
            if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_PHONE_STATE) == PackageManager.PERMISSION_GRANTED) {
                val tm = ctx.getSystemService(android.telephony.TelephonyManager::class.java)
                @Suppress("DEPRECATION")
                val state = if (Build.VERSION.SDK_INT >= 31) tm?.callStateForSubscription else tm?.callState
                if (state != null && state != android.telephony.TelephonyManager.CALL_STATE_IDLE) return true
            }
        } catch (_: Exception) { }
        return false
    }
}
