package com.cyberdeck.gaugelink

import android.app.Notification
import android.content.ComponentName
import android.content.Context
import android.provider.Settings
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import java.util.concurrent.Executors

/**
 * Phone notifications on the display: each new one appears for a few seconds in the display's status bar (`ESC _ O<text> ESC \`),
 * on top of whatever page it shows. Pictures, the canvas and video have no status bar, so nothing covers a mirrored screen.
 *
 * Off until switched on in the app, and Android additionally asks the user to allow notification access. Ongoing notifications
 * (music, navigation, this app's own) and group summaries are skipped, and one app gets at most one notice every few seconds.
 */
class NotifyForwarder : NotificationListenerService() {

    private val worker = Executors.newSingleThreadExecutor()
    private val lastByApp = HashMap<String, Long>()

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        if (!enabled(this) || !Display.isOpen) return
        val n = sbn.notification
        if (sbn.isOngoing || sbn.packageName == packageName || (n.flags and Notification.FLAG_GROUP_SUMMARY) != 0) return
        val now = System.currentTimeMillis()
        if (now - (lastByApp[sbn.packageName] ?: 0L) < 4000) return
        lastByApp[sbn.packageName] = now

        val app = runCatching { packageManager.getApplicationLabel(packageManager.getApplicationInfo(sbn.packageName, 0)).toString() }.getOrDefault("")
        val title = n.extras.getCharSequence(Notification.EXTRA_TITLE)?.toString().orEmpty()
        val text = n.extras.getCharSequence(Notification.EXTRA_TEXT)?.toString().orEmpty()
        val line = text(app, title, text) ?: return
        worker.execute { Display.command("O$line", 250, 100) }
    }

    override fun onDestroy() { worker.shutdownNow(); super.onDestroy() }

    companion object {
        private const val PREFS = "notify"

        fun enabled(ctx: Context) = ctx.getSharedPreferences(PREFS, 0).getBoolean("on", false)
        fun setEnabled(ctx: Context, on: Boolean) = ctx.getSharedPreferences(PREFS, 0).edit().putBoolean("on", on).apply()

        /** Whether Android lets this app read notifications (the user grants it in system settings). */
        fun permitted(ctx: Context): Boolean {
            val me = ComponentName(ctx, NotifyForwarder::class.java).flattenToString()
            return Settings.Secure.getString(ctx.contentResolver, "enabled_notification_listeners")?.split(':')?.contains(me) == true
        }

        /**
         * One status-bar line: "App: title - text", printable ASCII only (the display's font), at most 60 characters, and never an
         * ESC that could end the command early. null when there is nothing to show.
         */
        fun text(app: String, title: String, body: String): String? {
            val parts = listOf(app, title, body).map { it.trim() }
            val s = buildString {
                if (parts[0].isNotEmpty()) append(parts[0]).append(": ")
                append(parts[1])
                if (parts[1].isNotEmpty() && parts[2].isNotEmpty()) append(" - ")
                append(parts[2])
            }
            val clean = s.map { if (it in ' '..'~') it else ' ' }.joinToString("").replace(Regex(" +"), " ").trim()
            if (clean.isEmpty() || clean.endsWith(":")) return null
            return if (clean.length <= 60) clean else clean.take(59).trimEnd() + "~"
        }
    }
}
