package com.guardian.securitycenter

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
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
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

/**
 * Guardian 2 (CONTRACT-PART4.md): a purchase waiting for this phone — the member's own L2, or an L3 when this phone is
 * a verifier — posts a notification with Approve and Decline.
 *  - Decline works straight from the notification (no unlock): PurchaseActionReceiver posts the decision to the node.
 *  - Approve opens the app (Android asks for the unlock first), and the app asks for the fingerprint / face before it
 *    sends anything: an approval never happens from the shade.
 * Each request is notified once. PurchaseWatch checks /api/f/purchases/pending every 15 minutes while the app is closed;
 * the app itself checks every 30 seconds while open.
 */
object PurchaseAlerts {
    private const val CHANNEL = "purchase_approvals"
    private const val PREFS = "purchase_alerts"
    const val EXTRA_APPROVE = "purchase_approve"
    const val EXTRA_ID = "purchase_id"
    const val ACTION_DECLINE = "com.guardian.securitycenter.PURCHASE_DECLINE"

    fun notificationId(id: String): Int = 0x4700000 + (id.hashCode() and 0xFFFFF)

    private fun channel(ctx: Context): NotificationManager {
        val nm = ctx.getSystemService(NotificationManager::class.java)
        if (nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL, "Purchases waiting for you", NotificationManager.IMPORTANCE_HIGH).apply {
                description = "A purchase needs your OK, or a family member's purchase needs you as their verifier."
            })
        }
        return nm
    }

    fun allowed(ctx: Context) = Build.VERSION.SDK_INT < 33 ||
        ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    /** Post the notification unless this request was already notified. [level] is 2 (your OK) or 3 (family OK). */
    fun notifyOnce(ctx: Context, id: String, level: Int, title: String, text: String): Boolean {
        if (id.isEmpty() || (level != 2 && level != 3) || !allowed(ctx)) return false
        val p = ctx.getSharedPreferences(PREFS, 0)
        val seen = p.getString("notified", "")!!.split('\n').filter { it.isNotEmpty() }
        if (seen.contains(id)) return false
        p.edit().putString("notified", (seen.takeLast(199) + id).joinToString("\n")).apply()
        post(ctx, id, level, title, text)
        return true
    }

    private fun post(ctx: Context, id: String, level: Int, title: String, text: String) {
        val nm = channel(ctx)
        val n = notificationId(id)
        val open = Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            .putExtra(EXTRA_APPROVE, id)
        val openPi = PendingIntent.getActivity(ctx, n, open, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val decline = Intent(ctx, PurchaseActionReceiver::class.java).setAction(ACTION_DECLINE).putExtra(EXTRA_ID, id)
        val declinePi = PendingIntent.getBroadcast(ctx, n, decline, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val approveAction = NotificationCompat.Action.Builder(android.R.drawable.ic_lock_idle_lock, "Approve", openPi)
            .setAuthenticationRequired(true).build()                              // Android 12+: unlock before the app opens
        val declineAction = NotificationCompat.Action.Builder(android.R.drawable.ic_menu_close_clear_cancel, "Decline", declinePi).build()
        // the lock screen shows only that something is waiting: no shop, no amount
        val public = NotificationCompat.Builder(ctx, CHANNEL).setSmallIcon(android.R.drawable.stat_sys_warning)
            .setContentTitle(if (level == 3) "A family purchase is waiting for you" else "A purchase is waiting for your OK")
            .setContentText("Unlock to see it.").build()
        nm.notify(n, NotificationCompat.Builder(ctx, CHANNEL).setSmallIcon(android.R.drawable.stat_sys_warning)
            .setContentTitle(title).setContentText(text).setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setPriority(NotificationCompat.PRIORITY_HIGH).setCategory(NotificationCompat.CATEGORY_RECOMMENDATION)
            .setColor(if (level == 3) 0xFFEA6A1F.toInt() else 0xFFE3A008.toInt())
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE).setPublicVersion(public)
            .setContentIntent(openPi).addAction(declineAction).addAction(approveAction)
            .setAutoCancel(true).setOnlyAlertOnce(true).build())
    }

    /** This app stops being the one that notifies purchases (Guardian Money took over, or the household does not run
     *  the Money app): no more background checks, and what it already posted is taken down. */
    fun stop(ctx: Context) {
        try { WorkManager.getInstance(ctx).cancelUniqueWork(PurchaseWatch.WORK) } catch (_: Throwable) { }
        withdraw(ctx)
    }

    /** Take down what this app posted and forget it, without stopping its background check: the check itself calls
     *  this when it finds Guardian Money ready, so an alert is not shown by both apps until someone opens this one. */
    fun withdraw(ctx: Context) {
        try {
            val nm = ctx.getSystemService(NotificationManager::class.java)
            nm.activeNotifications.filter { it.notification.channelId == CHANNEL }.forEach { nm.cancel(it.id) }
        } catch (_: Throwable) { }
        // ...and forget which requests it notified: if this app has to take over again later (Guardian Money went
        // quiet), whatever is still waiting must be notified again, not silently skipped as "already shown"
        try { ctx.getSharedPreferences(PREFS, 0).edit().remove("notified").apply() } catch (_: Throwable) { }
    }

    fun cancel(ctx: Context, id: String) { try { ctx.getSystemService(NotificationManager::class.java).cancel(notificationId(id)) } catch (_: Exception) { } }

    /** Replace the notification with the outcome of a decline from the shade. */
    fun showResult(ctx: Context, id: String, text: String) {
        if (!allowed(ctx)) return
        channel(ctx).notify(notificationId(id), NotificationCompat.Builder(ctx, CHANNEL).setSmallIcon(android.R.drawable.stat_sys_warning)
            .setContentTitle("Guardian").setContentText(text).setPriority(NotificationCompat.PRIORITY_LOW)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC).setTimeoutAfter(15_000).setAutoCancel(true).build())
    }

    /** "auto"/"notify"/"confirm"/"family"/"block", "L2", 2 → 0..4 (-1 unknown). */
    fun levelOf(v: Any?): Int = when (val s = v?.toString()?.trim()?.lowercase() ?: "") {
        "auto", "l0", "0" -> 0; "notify", "l1", "1" -> 1; "confirm", "l2", "2" -> 2; "family", "l3", "3" -> 3; "block", "l4", "4" -> 4
        else -> s.toDoubleOrNull()?.toInt() ?: -1
    }

    /** One pending row from the node → a posted notification (when it is L2/L3 and new). */
    fun fromJson(ctx: Context, o: JSONObject) {
        val id = o.optString("request_id").ifEmpty { o.optString("id") }
        val status = (o.optString("decision").ifEmpty { o.optString("status") }).lowercase()
        if (id.isEmpty() || (status.isNotEmpty() && status != "pending" && status != "waiting" && status != "open")) return
        val level = levelOf(o.opt("level"))
        val m = o.opt("merchant")
        val merchant = (if (m is JSONObject) m.optString("name").ifEmpty { m.optString("domain") } else m?.toString() ?: "").ifEmpty { "a shop" }
        val amount = o.optDouble("amount", Double.NaN)
        val money = if (amount.isNaN()) "a purchase" else "$" + String.format(java.util.Locale.US, "%,.2f", amount)
        val who = o.optString("member_label").ifEmpty { o.optString("member_name") }
        val reasons = o.optJSONArray("reasons")
        val why = if (reasons != null && reasons.length() > 0) reasons.optString(0) + " " else ""
        val title = if (level == 3) "${who.ifEmpty { "Your family member" }} wants to pay $money at $merchant" else "Approve $money at $merchant?"
        notifyOnce(ctx, id, level, title, why + if (level == 3) "Waiting for family to approve." else "Waiting for your OK.")
    }
}

/** Decline from the notification: no unlock, no app. The node records it like any other decline. */
class PurchaseActionReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        if (intent.action != PurchaseAlerts.ACTION_DECLINE) return
        val id = intent.getStringExtra(PurchaseAlerts.EXTRA_ID) ?: return
        val app = ctx.applicationContext
        val done = goAsync()
        Thread {
            try {
                val r = PhoneAlerts.post(app, "/api/f/purchases/${URLEncoder.encode(id, "UTF-8")}/decide",
                    JSONObject().put("decision", "decline").put("note", "Declined from the notification"))
                PurchaseAlerts.showResult(app, id, if (r != null) "Declined. Nothing was paid." else "Guardian could not be reached. Open the app to decline.")
            } catch (_: Exception) {
                PurchaseAlerts.showResult(app, id, "Guardian could not be reached. Open the app to decline.")
            } finally { done.finish() }
        }.start()
    }
}

/** Every 15 minutes (with a network): purchases waiting for this phone, notified once each. */
class PurchaseWatch(ctx: Context, params: WorkerParameters) : Worker(ctx, params) {
    override fun doWork(): Result {
        // build 17: Guardian Money posts the purchase notifications once it is linked and may notify; it says so on
        // every run (AppLinks.reportReady) and Security Center steps back only while that is fresh. A Money app that
        // was installed but never opened, or lost its link, never silences Security Center.
        val money = AppLinks.isMoney(applicationContext)
        if (!money && AppLinks.moneyReady(applicationContext)) { PurchaseAlerts.withdraw(applicationContext); return Result.success() }
        val r = PhoneAlerts.get(applicationContext, "/api/f/purchases/pending")
        if (money) AppLinks.reportReady(applicationContext, r != null && PurchaseAlerts.allowed(applicationContext))
        if (r == null) return Result.success()
        val arr: JSONArray? = r.optJSONArray("pending") ?: r.optJSONArray("requests") ?: r.optJSONArray("items")
            ?: r.optString("value").takeIf { it.trim().startsWith("[") }?.let { try { JSONArray(it) } catch (_: Exception) { null } }
        if (arr != null) for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { PurchaseAlerts.fromJson(applicationContext, it) }
        return Result.success()
    }

    companion object {
        const val WORK = "purchase_watch"
        fun schedule(ctx: Context) {
            val req = PeriodicWorkRequestBuilder<PurchaseWatch>(15, TimeUnit.MINUTES)
                .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()).build()
            WorkManager.getInstance(ctx).enqueueUniquePeriodicWork(WORK, ExistingPeriodicWorkPolicy.KEEP, req)
        }
    }
}

