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
 * purchase), and one POST helper that reaches the person's own node with the phone's link code, the way
 * NodeCheck does for links. Both nodes are tried, like api.dart does.
 */
object PhoneAlerts {
    private const val CHANNEL = "phone_safety"
    const val EXTRA_KID_CARD = "kid_card"

    /** The label the node shows for this phone in computer events. */
    fun phoneLabel(): String {
        val m = Build.MODEL ?: "phone"
        val maker = (Build.MANUFACTURER ?: "").replaceFirstChar { it.uppercase() }
        return if (m.startsWith(maker, true) || maker.isEmpty()) m else "$maker $m"
    }

    fun notify(ctx: Context, id: Int, title: String, text: String, openKidCard: Boolean = false) {
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
        val nm = ctx.getSystemService(NotificationManager::class.java)
        if (nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL, "Phone safety", NotificationManager.IMPORTANCE_HIGH).apply {
                description = "Something changed on this phone that a scammer could be behind."
            })
        }
        val open = Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        if (openKidCard) open.putExtra(EXTRA_KID_CARD, true)
        val pi = PendingIntent.getActivity(ctx, id, open, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        nm.notify(id, NotificationCompat.Builder(ctx, CHANNEL).setSmallIcon(android.R.drawable.stat_sys_warning)
            .setContentTitle(title).setContentText(text).setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setPriority(NotificationCompat.PRIORITY_HIGH).setCategory(NotificationCompat.CATEGORY_ALARM)
            .setAutoCancel(true).setContentIntent(pi).build())
    }

    /** POST [body] to [path] on the person's node(s). Null when the phone is not linked or nothing answered. */
    fun post(ctx: Context, path: String, body: JSONObject): JSONObject? {
        val p = ctx.getSharedPreferences("FlutterSharedPreferences", 0)
        val token = p.getString("flutter.token", null)?.takeIf { it.isNotEmpty() } ?: return null
        val servers = LinkedHashSet<String>()
        // shared_preferences stores a string list with a type prefix before the JSON
        p.getString("flutter.servers", null)?.let { raw ->
            val i = raw.indexOf('[')
            if (i >= 0) try { val a = org.json.JSONArray(raw.substring(i)); for (k in 0 until a.length()) servers.add(a.getString(k).trimEnd('/')) } catch (_: Exception) {}
        }
        p.getString("flutter.server", null)?.trimEnd('/')?.takeIf { it.isNotEmpty() }?.let { servers.add(it) }
        for (base in servers) {
            val c = try { URL("$base$path").openConnection() as HttpURLConnection } catch (_: Exception) { continue }
            try {
                c.requestMethod = "POST"; c.connectTimeout = 4000; c.readTimeout = 8000; c.doOutput = true
                c.setRequestProperty("content-type", "application/json"); c.setRequestProperty("authorization", "Bearer $token")
                c.outputStream.use { it.write(body.toString().toByteArray()) }
                val code = c.responseCode
                if (code in 502..504) continue                      // the proxy is up but the node is not: try the other one
                if (code != 200) return null
                return JSONObject(c.inputStream.bufferedReader().readText())
            } catch (_: Exception) { continue } finally { c.disconnect() }
        }
        return null
    }
}
