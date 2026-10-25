package com.guardian.securitycenter

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import androidx.work.Constraints
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.Worker
import androidx.work.WorkerParameters
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

/**
 * Part 8 (CONTRACT-PART8.md, Module D) - "Is this really my grandson?" on the CLAIMED person's phone.
 *
 * When a protected person asks Guardian to check that a family member is really the one calling / texting / emailing,
 * the node queues a question for that family member's phone. This posts it as a high-priority notification:
 *   "Are you contacting <name> right now by phone?"  [Yes] [No] [Not me]
 *  - "No" and "Not me" work straight from the lock screen (no unlock): saying no can never be blocked by a lock.
 *  - "Yes" needs the phone unlocked first (Android 12+ setAuthenticationRequired), so a thief holding the phone cannot
 *    vouch for a scammer.
 * The answer goes to the node with this phone's link code (PhoneAlerts.request); the asker's phone sees it within seconds.
 * The app polls while it is open; IdentityWatch checks every 15 minutes while it is closed (there is no push channel).
 */
object IdentityAlerts {
    private const val CHANNEL = "identity_checks"
    private const val PREFS = "identity_alerts"
    const val EXTRA_VERIFY = "identity_verify_id"
    const val EXTRA_VERIFY_JSON = "identity_verify_json"
    const val EXTRA_ID = "identity_id"
    const val EXTRA_ANSWER = "identity_answer"
    const val ACTION_ANSWER = "com.guardian.securitycenter.IDENTITY_ANSWER"
    /** The node's inbox of questions for THIS phone, and where an answer goes ({id} is replaced). */
    const val INBOX = "/api/f/identity/verify-contact/inbox"
    const val ANSWER = "/api/f/identity/verify-contact/{id}/answer"

    fun notificationId(id: String): Int = 0x4800000 + (id.hashCode() and 0xFFFFF)

    private fun channel(ctx: Context): NotificationManager {
        val nm = ctx.getSystemService(NotificationManager::class.java)
        if (nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL, "Is it really you?", NotificationManager.IMPORTANCE_HIGH).apply {
                description = "A family member is checking that it is really you contacting them."
            })
        }
        return nm
    }

    private fun allowed(ctx: Context) = Build.VERSION.SDK_INT < 33 ||
        ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    fun channelWords(c: String): String = when (c.lowercase()) {
        "call", "phone" -> "a phone call"; "text", "sms" -> "text message"; "email", "mail" -> "email"; "in_person" -> "in person"
        "video" -> "a video call"; else -> c.ifEmpty { "a message" }
    }

    /** "Are you contacting Mum right now by a phone call?" */
    fun question(asker: String, channel: String): String {
        val who = asker.ifEmpty { "your family member" }
        val how = channelWords(channel)
        return if (channel.lowercase() == "in_person") "Are you with $who in person right now?" else "Are you contacting $who right now by $how?"
    }

    /** Post the question once per request id. */
    fun notifyOnce(ctx: Context, id: String, asker: String, channel: String): Boolean {
        if (id.isEmpty() || !allowed(ctx)) return false
        val p = ctx.getSharedPreferences(PREFS, 0)
        val seen = p.getString("notified", "")!!.split('\n').filter { it.isNotEmpty() }
        if (seen.contains(id)) return false
        p.edit().putString("notified", (seen.takeLast(199) + id).joinToString("\n")).apply()
        post(ctx, id, asker, channel)
        return true
    }

    private fun answerIntent(ctx: Context, id: String, answer: String, n: Int): PendingIntent {
        val i = Intent(ctx, IdentityAnswerReceiver::class.java).setAction(ACTION_ANSWER).putExtra(EXTRA_ID, id).putExtra(EXTRA_ANSWER, answer)
            .setData(Uri.parse("guardian-identity://$n/$answer"))                // a distinct PendingIntent per button
        return PendingIntent.getBroadcast(ctx, n, i, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
    }

    private fun post(ctx: Context, id: String, asker: String, channel: String) {
        val nm = channel(ctx)
        val n = notificationId(id)
        val open = Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            .putExtra(EXTRA_VERIFY, id)
            .putExtra(EXTRA_VERIFY_JSON, JSONObject().put("id", id).put("from", asker).put("channel", channel).toString())
        val openPi = PendingIntent.getActivity(ctx, n, open, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val yes = NotificationCompat.Action.Builder(android.R.drawable.ic_lock_idle_lock, "Yes, it's me", answerIntent(ctx, id, "yes", n))
            .setAuthenticationRequired(true).build()                                   // unlock first: a thief can't vouch
        val no = NotificationCompat.Action.Builder(android.R.drawable.ic_menu_close_clear_cancel, "No", answerIntent(ctx, id, "no", n)).build()
        val notMe = NotificationCompat.Action.Builder(android.R.drawable.ic_dialog_alert, "Not me", answerIntent(ctx, id, "not_me", n)).build()
        val text = "Only say yes if you are. If it isn't you, someone may be pretending to be you."
        // the lock screen names nobody, but keeps "No" and "Not me" one tap away
        val public = NotificationCompat.Builder(ctx, CHANNEL).setSmallIcon(android.R.drawable.stat_sys_warning)
            .setContentTitle("A family member is checking it's really you").setContentText("Is it you contacting them right now?")
            .addAction(no).addAction(notMe).addAction(yes).build()
        nm.notify(n, NotificationCompat.Builder(ctx, CHANNEL).setSmallIcon(android.R.drawable.stat_sys_warning)
            .setContentTitle(question(asker, channel)).setContentText(text).setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setPriority(NotificationCompat.PRIORITY_MAX).setCategory(NotificationCompat.CATEGORY_CALL)
            .setColor(0xFF1F8F63.toInt()).setVisibility(NotificationCompat.VISIBILITY_PRIVATE).setPublicVersion(public)
            .setContentIntent(openPi).addAction(no).addAction(notMe).addAction(yes)
            .setTimeoutAfter(5 * 60_000L).setAutoCancel(true).setOnlyAlertOnce(true).build())
    }

    fun cancel(ctx: Context, id: String) { try { ctx.getSystemService(NotificationManager::class.java).cancel(notificationId(id)) } catch (_: Exception) { } }

    fun showResult(ctx: Context, id: String, text: String) {
        if (!allowed(ctx)) return
        channel(ctx).notify(notificationId(id), NotificationCompat.Builder(ctx, CHANNEL).setSmallIcon(android.R.drawable.stat_sys_warning)
            .setContentTitle("Guardian").setContentText(text).setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setPriority(NotificationCompat.PRIORITY_LOW).setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setTimeoutAfter(20_000).setAutoCancel(true).build())
    }

    fun answerPath(id: String): String = ANSWER.replace("{id}", URLEncoder.encode(id, "UTF-8"))

    /** One inbox row from the node -> a posted notification (when it is still waiting and new). */
    fun fromJson(ctx: Context, o: JSONObject) {
        val id = o.optString("id").ifEmpty { o.optString("request_id") }
        val status = o.optString("status").lowercase()
        if (id.isEmpty() || (status.isNotEmpty() && status != "pending" && status != "waiting" && status != "open")) return
        val asker = o.optString("from").ifEmpty { o.optString("asker_label").ifEmpty { o.optString("asker").ifEmpty { o.optString("member_label") } } }
        notifyOnce(ctx, id, asker, o.optString("channel"))
    }

    fun rows(r: JSONObject?): JSONArray? = r?.optJSONArray("requests") ?: r?.optJSONArray("pending") ?: r?.optJSONArray("items")
        ?: r?.optString("value")?.takeIf { it.trim().startsWith("[") }?.let { try { JSONArray(it) } catch (_: Exception) { null } }

    /**
     * "Share" a contact (a vCard) into Guardian: "Who's this number?" for the number on it. Only the TEL lines are returned
     * (names, addresses and photos on the card never reach Flutter), at most five.
     */
    fun sharedContactNumbers(ctx: Context, i: Intent?): List<String>? {
        if (i?.action != Intent.ACTION_SEND) return null
        val type = i.type?.lowercase() ?: return null
        if (type != "text/x-vcard" && type != "text/vcard" && type != "text/directory") return null
        @Suppress("DEPRECATION")
        val uri = (if (Build.VERSION.SDK_INT >= 33) i.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java) else i.getParcelableExtra(Intent.EXTRA_STREAM))
        val text = try {
            if (uri != null) ctx.contentResolver.openInputStream(uri)?.use { s -> val b = ByteArray(64 * 1024); val n = s.read(b); if (n > 0) String(b, 0, n) else "" } ?: ""
            else i.getStringExtra(Intent.EXTRA_TEXT) ?: ""
        } catch (_: Exception) { "" }
        val nums = text.lineSequence().filter { it.uppercase().startsWith("TEL") }
            .map { it.substringAfter(':').trim().removePrefix("tel:") }.filter { n -> n.count { it.isDigit() } >= 3 }.take(5).toList()
        return nums.ifEmpty { null }
    }

    /** "Share" an .eml or a saved "Show original" text into Guardian: copied to the cache (256 KB at most) for Flutter. */
    fun sharedEmail(ctx: Context, i: Intent?): String? {
        if (i?.action != Intent.ACTION_SEND) return null
        val type = i.type ?: return null
        val isMail = type.startsWith("message/") || type == "application/eml" || type == "text/x-eml"
        val textFile = type == "text/plain" && i.getStringExtra(Intent.EXTRA_TEXT).isNullOrEmpty()
        if (!isMail && !textFile) return null
        @Suppress("DEPRECATION")
        val uri = (if (Build.VERSION.SDK_INT >= 33) i.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java) else i.getParcelableExtra(Intent.EXTRA_STREAM)) ?: return null
        return try {
            val dir = File(ctx.cacheDir, "shared").apply { mkdirs() }
            dir.listFiles()?.filter { System.currentTimeMillis() - it.lastModified() > 3600_000 }?.forEach { it.delete() }
            val out = File(dir, "mail_${System.currentTimeMillis()}.eml")
            val max = 256L * 1024
            ctx.contentResolver.openInputStream(uri)?.use { input ->
                out.outputStream().use { o ->
                    val buf = ByteArray(8192); var total = 0L
                    while (true) { val r = input.read(buf); if (r < 0) break; total += r; if (total > max) break; o.write(buf, 0, r) }
                }
            } ?: return null
            out.absolutePath                                       // a longer message is cut at 256 KB: the headers come first
        } catch (_: Exception) { null }
    }
}

/** Yes / No / Not me from the notification. "Yes" only arrives after Android unlocked the phone. */
class IdentityAnswerReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        if (intent.action != IdentityAlerts.ACTION_ANSWER) return
        val id = intent.getStringExtra(IdentityAlerts.EXTRA_ID) ?: return
        val answer = intent.getStringExtra(IdentityAlerts.EXTRA_ANSWER) ?: return
        if (answer !in setOf("yes", "no", "not_me")) return
        val app = ctx.applicationContext
        val done = goAsync()
        Thread {
            try {
                val r = PhoneAlerts.request(app, "POST", IdentityAlerts.answerPath(id), JSONObject().put("answer", answer).put("via", "notification"))
                val ok = r != null && r.code in 200..299
                IdentityAlerts.showResult(app, id, when {
                    !ok -> "Guardian could not be reached. Open the app to answer, or call them back on the number you know."
                    answer == "yes" -> "Thanks. They've been told it really is you."
                    else -> "Thanks. They've been told it isn't you, and your family has been warned."
                })
            } catch (_: Exception) {
                IdentityAlerts.showResult(app, id, "Guardian could not be reached. Open the app to answer.")
            } finally { done.finish() }
        }.start()
    }
}

/** Every 15 minutes (with a network): questions waiting for this phone, notified once each. */
class IdentityWatch(ctx: Context, params: WorkerParameters) : Worker(ctx, params) {
    override fun doWork(): Result {
        val arr = IdentityAlerts.rows(PhoneAlerts.get(applicationContext, IdentityAlerts.INBOX)) ?: return Result.success()
        for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { IdentityAlerts.fromJson(applicationContext, it) }
        return Result.success()
    }

    companion object {
        fun schedule(ctx: Context) {
            val req = PeriodicWorkRequestBuilder<IdentityWatch>(15, TimeUnit.MINUTES)
                .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()).build()
            WorkManager.getInstance(ctx).enqueueUniquePeriodicWork("identity_watch", ExistingPeriodicWorkPolicy.KEEP, req)
        }
    }
}
