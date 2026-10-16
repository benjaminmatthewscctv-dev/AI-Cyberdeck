package com.guardian.securitycenter

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.provider.CallLog
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import org.json.JSONArray
import org.json.JSONObject

/**
 * Suspect calls, recorded the moment Android hands a call to the screening service.
 *
 * Android only passes numbers that are NOT in the person's contacts to a screening app, so every call
 * seen here is from an unknown number. A call is "suspect" when the node's reputation says scam / spam /
 * robocall, or (setting, on by default) simply because the number is unknown. Each one is queued for the
 * Flutter side (which keeps the list, durations and transcripts) and announced with a notification whose
 * "Transcribe" action opens listen-along for that call. Nothing here records audio.
 *
 * Numbers stay on the phone: the queue and the list live in this app's private storage.
 */
object SuspectCalls {
    private const val PREFS = "sc_suspects"
    private const val CHANNEL = "suspect_calls"
    const val EXTRA_ID = "suspect_id"

    fun unknownIsSuspect(ctx: Context): Boolean = ctx.getSharedPreferences(PREFS, 0).getBoolean("unknown_is_suspect", true)
    fun setUnknownIsSuspect(ctx: Context, on: Boolean) = ctx.getSharedPreferences(PREFS, 0).edit().putBoolean("unknown_is_suspect", on).apply()
    private fun trusted(ctx: Context): Set<String> = ctx.getSharedPreferences(PREFS, 0).getStringSet("trusted", emptySet()) ?: emptySet()
    fun trust(ctx: Context, number: String) {
        val p = ctx.getSharedPreferences(PREFS, 0)
        p.edit().putStringSet("trusted", trusted(ctx) + digits(number)).apply()
    }
    fun digits(n: String): String = n.filter { it.isDigit() }.takeLast(10)

    /**
     * Called by the screening service. Returns true when the call was recorded as suspect. [verification] is the
     * network's STIR/SHAKEN verdict (Part 3 #8): "verified", "not_verified", "failed" or "" when it said nothing.
     */
    fun record(ctx: Context, number: String, action: String, category: String?, reason: String?, verification: String = ""): Boolean {
        if (digits(number) in trusted(ctx)) return false
        val flagged = action != "allow" || category in setOf("scam", "spam", "robocall")
        if (!flagged && !unknownIsSuspect(ctx)) return false
        val at = System.currentTimeMillis()
        val id = "c$at"
        val item = JSONObject().put("id", id).put("number", number).put("at", at).put("action", action)
            .put("category", category ?: if (flagged) "suspect" else "unknown").put("reason", reason ?: "")
        if (verification.isNotEmpty()) item.put("verification", verification)
        val p = ctx.getSharedPreferences(PREFS, 0)
        synchronized(this) {
            val q = JSONArray(p.getString("queue", "[]"))
            q.put(item)
            p.edit().putString("queue", q.toString()).apply()
        }
        notify(ctx, id, number, action, flagged, category)
        return true
    }

    /** Hand the queued calls to Flutter and clear the queue. */
    fun drain(ctx: Context): String {
        val p = ctx.getSharedPreferences(PREFS, 0)
        synchronized(this) {
            val s = p.getString("queue", "[]") ?: "[]"
            p.edit().putString("queue", "[]").apply()
            return s
        }
    }

    private fun notify(ctx: Context, id: String, number: String, action: String, flagged: Boolean, category: String?) {
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
        val nm = ctx.getSystemService(NotificationManager::class.java)
        if (nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL, "Suspect calls", NotificationManager.IMPORTANCE_HIGH).apply {
                description = "An unknown or reported number is calling. Tap Transcribe to listen along on speaker."
            })
        }
        val open = Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            .putExtra(EXTRA_ID, id)
        val pi = PendingIntent.getActivity(ctx, id.hashCode(), open, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val title = when {
            action == "reject" -> "Blocked a reported scam number"
            flagged -> "Suspect call: reported ${category ?: "spam"}"
            else -> "Unknown number calling"
        }
        val text = if (action == "reject") "$number was rejected before it rang. It is in your Calls list."
                   else "$number. Answer on speaker and tap Transcribe to check it as you talk."
        val b = NotificationCompat.Builder(ctx, CHANNEL).setSmallIcon(android.R.drawable.stat_sys_warning)
            .setContentTitle(title).setContentText(text).setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setPriority(NotificationCompat.PRIORITY_HIGH).setCategory(NotificationCompat.CATEGORY_CALL)
            .setAutoCancel(true).setContentIntent(pi)
        if (action != "reject") b.addAction(android.R.drawable.ic_btn_speak_now, "Transcribe", pi)
        nm.notify(id.hashCode(), b.build())
    }

    /** Duration in seconds of the call from this number that started around `sinceMs`, from the call log. */
    fun callLogDuration(ctx: Context, number: String, sinceMs: Long): Int? {
        if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_CALL_LOG) != PackageManager.PERMISSION_GRANTED) return null
        val want = digits(number)
        ctx.contentResolver.query(CallLog.Calls.CONTENT_URI, arrayOf(CallLog.Calls.NUMBER, CallLog.Calls.DATE, CallLog.Calls.DURATION),
            "${CallLog.Calls.DATE} >= ? AND ${CallLog.Calls.DATE} <= ?", arrayOf((sinceMs - 120_000).toString(), (sinceMs + 120_000).toString()),
            "${CallLog.Calls.DATE} ASC")?.use { c ->
            while (c.moveToNext()) {
                if (digits(c.getString(0) ?: "") == want) return c.getLong(2).toInt()
            }
        }
        return null
    }
}
