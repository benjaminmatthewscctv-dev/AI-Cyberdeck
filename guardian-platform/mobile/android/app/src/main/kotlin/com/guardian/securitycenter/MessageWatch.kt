package com.guardian.securitycenter

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import kotlin.concurrent.thread

/**
 * Connected apps: Google Voice, text messages, WhatsApp, Messenger and the other apps a scammer can reach
 * the person through. Android gives no app access to another app's messages; what it does allow, with the
 * person's explicit permission in system settings, is reading the notifications those apps post. So:
 *
 *   - a message notification from a connected app is scored by the on-device cue engine (Cues.kt);
 *   - a link is checked with the person's own node, and only when the wording already looks wrong;
 *   - an internet call (Google Voice, WhatsApp...) from a bare number is added to the Calls list with the
 *     same "Transcribe" offer as a carrier call. A call from a saved contact is left alone.
 *
 * What is kept for a flagged message: which app, when, the score, the cue names, the matched phrases and
 * the host of a bad link. Never the sender, never the message. An unflagged message leaves no trace.
 */
class MessageWatch : NotificationListenerService() {
    private val seen = LinkedHashSet<Int>()
    private val calls = HashMap<String, Long>()
    private val timer = Handler(Looper.getMainLooper())

    /** This service lives as long as notification access is on, so it is also where the phone-side watchers tick. */
    private val tick = object : Runnable {
        override fun run() {
            try { AccessibilityWatch.check(this@MessageWatch); SimCanary.start(this@MessageWatch) } catch (_: Throwable) { }
            // Part 3: the crypto-ATM look (only while a call is active) and the install-guard receiver, which must be runtime-registered
            try { CryptoAtm.start(this@MessageWatch); CryptoAtm.check(this@MessageWatch); InstallGuard.register(this@MessageWatch) } catch (_: Throwable) { }
            timer.postDelayed(this, PERIOD_MS)
        }
    }

    override fun onListenerConnected() { super.onListenerConnected(); timer.removeCallbacks(tick); timer.post(tick) }
    override fun onDestroy() { timer.removeCallbacks(tick); try { InstallGuard.unregister(this) } catch (_: Throwable) { }; super.onDestroy() }

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        try { handle(sbn) } catch (_: Throwable) { /* another app's odd notification must never crash the listener */ }
    }

    private fun handle(sbn: StatusBarNotification) {
        val pkg = sbn.packageName
        if (pkg == packageName) return
        val n = sbn.notification
        if (n.flags and Notification.FLAG_GROUP_SUMMARY != 0) return
        if (pkg in KidsMode.STORES) { purchase(pkg, n.extras); return }          // a store receipt on a child's phone, nothing else
        if (MoneyWatch.watched(this, pkg)) { money(pkg, n); return }              // Part 3 #1: a bank / payment / retailer alert -> an event, never the text
        if (!WatchedApps.isOn(this, pkg)) return
        val label = WatchedApps.label(pkg)
        if (n.category == Notification.CATEGORY_CALL) {
            voipCall(sbn.key, label, n.extras.getCharSequence(Notification.EXTRA_TITLE)?.toString() ?: "")
            return
        }
        if (n.flags and Notification.FLAG_ONGOING_EVENT != 0) return
        val text = lastText(n.extras)
        if (text.length < 12) return
        val h = (pkg + text).hashCode()
        synchronized(seen) {
            if (!seen.add(h)) return                         // apps re-post the same notification as it updates
            if (seen.size > 300) seen.remove(seen.first())
        }
        try { KidPatterns.scan(this, label, text) } catch (_: Throwable) { }   // Part 3 #25: only with the parent's consent; ids only
        val base = Cues.score(text, WatchedApps.muted(this))
        val r = if (TeenCues.applies(this)) TeenCues.merge(base, TeenCues.score(text, WatchedApps.muted(this))) else base   // Part 3 #24
        if (r.score == 0) return                             // ordinary message: nothing kept, nothing sent
        // a sign-in code arriving by text is normal; someone *asking* for one is the scam, and that takes another cue
        if (r.keys == listOf("credential_request")) return
        val urls = LINK.findAll(text).map { it.value.trimEnd('.', ',', ')', '!', '?') }.take(2).toList()
        if (r.score < 25 && urls.isEmpty()) return
        thread {
            try {
                var score = r.score + if (urls.isNotEmpty()) 10 else 0
                var verdict = ""; var host = ""
                for (u in urls) {
                    val v = NodeCheck.check(this, u) ?: continue
                    if (v == "block" || v == "hold" || v == "warn") { verdict = v; host = hostOf(u); break }
                }
                if (verdict == "block" || verdict == "hold") score = maxOf(score, 85) else if (verdict == "warn") score = maxOf(score, 50)
                if (score >= 25) FlaggedMessages.record(this, pkg, label, minOf(100, score), r, verdict, host)
            } catch (_: Throwable) { }
        }
    }

    /** An internet call. A saved contact shows a name; a stranger shows a bare number: only that one is suspect. */
    private fun voipCall(key: String, label: String, title: String) {
        val t = title.trim()
        if (t.count { it.isDigit() } < 7 || t.any { it.isLetter() }) return
        val now = System.currentTimeMillis()
        synchronized(calls) {
            if (now - (calls[key] ?: 0) < 120_000) return     // the ringing notification updates many times
            calls[key] = now
            if (calls.size > 50) calls.entries.removeIf { now - it.value > 600_000 }
        }
        SuspectCalls.record(this, t, "allow", "unknown", "$label call")
    }

    /**
     * Part 3 #1/#3: a notification from a bank, P2P or retailer app. The template decides the kind of event and the
     * amount bucket; MoneyWatch posts it. The text is not kept, and it is not run through the scam cues (it is the
     * bank's own alert, not a message from a stranger).
     */
    private fun money(pkg: String, n: Notification) {
        if (n.flags and Notification.FLAG_ONGOING_EVENT != 0) return
        val title = n.extras.getCharSequence(Notification.EXTRA_TITLE)?.toString() ?: ""
        val all = "$title ${lastText(n.extras)}".trim()
        if (all.length < 8) return
        val h = (pkg + all).hashCode()
        synchronized(seen) { if (!seen.add(h)) return; if (seen.size > 300) seen.remove(seen.first()) }
        MoneyWatch.handle(this, pkg, all)
    }

    /**
     * Area 5: Google Play's own "You bought…" / receipt notifications on a child's phone. Only the amount and
     * the item name leave the phone; the parent is told when it passes the limit, and the child sees a calm card.
     */
    private fun purchase(pkg: String, ex: Bundle) {
        if (!KidsMode.child(this)) return
        val title = ex.getCharSequence(Notification.EXTRA_TITLE)?.toString() ?: ""
        val text = lastText(ex)
        val all = "$title $text".trim()
        if (all.length < 6 || !KidsMode.PURCHASE_WORDS.containsMatchIn(all)) return
        val (amount, currency) = KidsMode.amount(all) ?: return
        val h = (pkg + all).hashCode()
        synchronized(seen) { if (!seen.add(h)) return; if (seen.size > 300) seen.remove(seen.first()) }
        val app = KidsMode.itemName(title, text)
        thread {
            try {
                val r = PhoneAlerts.post(this, "/api/f/kids/purchase", JSONObject().put("app", app).put("amount", amount).put("currency", currency)) ?: return@thread
                if (r.optBoolean("alert")) {
                    PhoneAlerts.notify(this, ("buy$h").hashCode(), "About that purchase",
                        r.optString("message").ifEmpty { "A purchase of $amount $currency was just made on this phone. Your parent has been told. Tap to see why that matters." },
                        openKidCard = true)
                }
            } catch (_: Throwable) { }
        }
    }

    private fun lastText(ex: Bundle): String {
        @Suppress("DEPRECATION")
        val msgs = ex.getParcelableArray(Notification.EXTRA_MESSAGES)
        val last = (msgs?.lastOrNull() as? Bundle)?.getCharSequence("text")
        return (last ?: ex.getCharSequence(Notification.EXTRA_BIG_TEXT) ?: ex.getCharSequence(Notification.EXTRA_TEXT) ?: "").toString()
    }

    companion object {
        const val PERIOD_MS = 5 * 60_000L
        val LINK = Regex("""https?://\S+|\b(?:[a-z0-9-]+\.)+(?:com|net|org|info|xyz|top|site|online|shop|link|click|live|app|co|io|us|cc|me|ly|vip|icu)(?:/\S*)?""", RegexOption.IGNORE_CASE)

        fun hostOf(u: String): String = try { URL(if (u.startsWith("http", true)) u else "https://$u").host.lowercase() } catch (_: Exception) { "" }

        fun enabled(ctx: Context): Boolean {
            val on = Settings.Secure.getString(ctx.contentResolver, "enabled_notification_listeners") ?: return false
            val me = ComponentName(ctx, MessageWatch::class.java)
            return on.split(":").any { ComponentName.unflattenFromString(it) == me }
        }
    }
}

/** Which apps are connected. Everything on the list is on by default once the person grants notification access. */
object WatchedApps {
    private const val PREFS = "sc_watch"
    val APPS: Map<String, String> = linkedMapOf(
        "com.google.android.apps.googlevoice" to "Google Voice",
        "com.google.android.apps.messaging" to "Messages",
        "com.samsung.android.messaging" to "Samsung Messages",
        "com.whatsapp" to "WhatsApp",
        "com.facebook.orca" to "Messenger",
        "com.facebook.katana" to "Facebook",
        "com.instagram.android" to "Instagram",
        "org.telegram.messenger" to "Telegram",
        "org.thoughtcrime.securesms" to "Signal",
        "com.snapchat.android" to "Snapchat",
        "com.twitter.android" to "X",
        "com.zhiliaoapp.musically" to "TikTok",
        "com.discord" to "Discord",
        "com.linkedin.android" to "LinkedIn",
        "com.google.android.gm" to "Gmail",
        "com.microsoft.office.outlook" to "Outlook",
    )
    private fun off(ctx: Context): Set<String> = ctx.getSharedPreferences(PREFS, 0).getStringSet("off", emptySet()) ?: emptySet()
    fun label(pkg: String): String = APPS[pkg] ?: pkg
    fun isOn(ctx: Context, pkg: String): Boolean = pkg in APPS && pkg !in off(ctx)
    fun set(ctx: Context, pkg: String, on: Boolean) {
        val s = off(ctx).toMutableSet()
        if (on) s.remove(pkg) else s.add(pkg)
        ctx.getSharedPreferences(PREFS, 0).edit().putStringSet("off", s).apply()
    }
    fun muted(ctx: Context): Set<String> = ctx.getSharedPreferences(PREFS, 0).getStringSet("muted", emptySet()) ?: emptySet()
    fun setMuted(ctx: Context, phrases: List<String>) = ctx.getSharedPreferences(PREFS, 0).edit().putStringSet("muted", phrases.toSet()).apply()

    /** Remote-control apps a scammer talks people into installing, and accessibility services that are not the phone maker's. */
    private val REMOTE: Map<String, String> = linkedMapOf(
        "com.anydesk.anydeskandroid" to "AnyDesk", "com.teamviewer.quicksupport.market" to "TeamViewer QuickSupport",
        "com.teamviewer.teamviewer.market.mobile" to "TeamViewer", "com.teamviewer.host.market" to "TeamViewer Host",
        "com.carriez.flutter_hbb" to "RustDesk", "com.sand.airdroid" to "AirDroid", "com.sand.airmirror" to "AirMirror",
        "com.logmein.rescuemobile" to "LogMeIn Rescue", "com.screenconnect.androidclient" to "ScreenConnect",
        "com.splashtop.streamer.addon.samsung" to "Splashtop",
        "com.zoho.assist.agent" to "Zoho Assist", "net.supremocontrol.android" to "Supremo", "com.islonline.isllight.mobile.android" to "ISL Light",
    )
    fun risky(ctx: Context): String {
        val a = JSONArray()
        for ((pkg, label) in REMOTE) if (installed(ctx, pkg)) a.put(label)
        val acc = android.provider.Settings.Secure.getString(ctx.contentResolver, "enabled_accessibility_services") ?: ""
        for (svc in acc.split(":")) {
            val pkg = svc.substringBefore('/').trim()
            if (pkg.isEmpty() || pkg == ctx.packageName) continue
            if (listOf("com.google.", "com.samsung.", "com.android.", "com.sec.").any { pkg.startsWith(it) }) continue
            a.put("Accessibility access: " + (REMOTE[pkg] ?: pkg))
        }
        return a.toString()
    }

    private fun installed(ctx: Context, pkg: String): Boolean = try { ctx.packageManager.getPackageInfo(pkg, 0); true } catch (_: Exception) { false }
    fun list(ctx: Context): String {
        val a = JSONArray()
        for ((pkg, label) in APPS) a.put(JSONObject().put("pkg", pkg).put("label", label).put("installed", installed(ctx, pkg)).put("on", isOn(ctx, pkg)))
        return a.toString()
    }
}

/**
 * Area 5: the child-phone profile, mirrored from the node (Settings → "This is a child's phone") so the
 * listener knows to read store receipts. The node keeps the real profile and the purchase limit.
 */
object KidsMode {
    private const val PREFS = "sc_kids"
    val STORES = setOf("com.android.vending")
    val PURCHASE_WORDS = Regex("""\b(purchase|purchased|bought|receipt|order|payment|charged|subscription|renew|renewed|thank you for)\b""", RegexOption.IGNORE_CASE)
    private val MONEY = Regex("""(?:(\$|USD|US\$|€|EUR|£|GBP)\s?(\d{1,5}(?:,\d{3})*(?:\.\d{2})?))|(?:(\d{1,5}(?:,\d{3})*(?:\.\d{2})?)\s?(USD|dollars|EUR|GBP))""", RegexOption.IGNORE_CASE)

    fun child(ctx: Context): Boolean = ctx.getSharedPreferences(PREFS, 0).getBoolean("child", false)
    fun set(ctx: Context, on: Boolean, limit: Double) =
        ctx.getSharedPreferences(PREFS, 0).edit().putBoolean("child", on).putFloat("limit", limit.toFloat()).apply()

    /** "$12.99", "USD 4.99", "4.99 USD" → (12.99, "USD"); null when no amount is in the text. */
    fun amount(text: String): Pair<Double, String>? {
        val m = MONEY.find(text) ?: return null
        val raw = (m.groupValues[2].ifEmpty { m.groupValues[3] }).replace(",", "")
        val cur = (m.groupValues[1].ifEmpty { m.groupValues[4] }).uppercase()
        val v = raw.toDoubleOrNull() ?: return null
        val code = when (cur) { "$", "US$", "DOLLARS" -> "USD"; "€" -> "EUR"; "£" -> "GBP"; else -> cur }
        return Pair(v, code)
    }

    /** The item or app named in the receipt, with the money taken out; falls back to the store name. */
    fun itemName(title: String, text: String): String {
        val t = title.replace(MONEY, "").replace(Regex("""\s+"""), " ").trim(' ', ':', '-', '·')
        val body = text.replace(MONEY, "").replace(Regex("""\s+"""), " ").trim()
        val pick = when {
            t.isNotEmpty() && !PURCHASE_WORDS.containsMatchIn(t) -> t
            body.isNotEmpty() -> body
            else -> t
        }
        return pick.take(60).ifEmpty { "Google Play" }
    }
}

/** Ask the person's own node about one link, with the phone's link code. Null when not linked or unreachable. */
object NodeCheck {
    fun check(ctx: Context, url: String): String? {
        val p = ctx.getSharedPreferences("FlutterSharedPreferences", 0)
        val server = p.getString("flutter.server", null)?.trimEnd('/') ?: return null
        val token = p.getString("flutter.token", null) ?: return null
        if (server.isEmpty() || token.isEmpty()) return null
        val c = URL("$server/api/ext/check").openConnection() as HttpURLConnection
        return try {
            c.requestMethod = "POST"; c.connectTimeout = 4000; c.readTimeout = 6000; c.doOutput = true
            c.setRequestProperty("content-type", "application/json"); c.setRequestProperty("authorization", "Bearer $token")
            val full = if (url.startsWith("http", true)) url else "https://$url"
            c.outputStream.use { it.write(JSONObject().put("url", full).put("context", "navigation").toString().toByteArray()) }
            if (c.responseCode != 200) return null
            val j = JSONObject(c.inputStream.bufferedReader().readText())
            // a node in shadow mode answers "allow" and says what it would have done
            j.optString("shadow_would").ifEmpty { j.optString("action") }
        } catch (_: Exception) { null } finally { c.disconnect() }
    }
}

/** Flagged messages, queued for the Flutter side (which keeps the list). */
object FlaggedMessages {
    private const val PREFS = "sc_messages"
    private const val CHANNEL = "suspect_messages"
    const val EXTRA_ID = "message_id"

    fun record(ctx: Context, pkg: String, label: String, score: Int, r: Cues.Result, verdict: String, host: String) {
        val at = System.currentTimeMillis()
        val id = "m$at"
        val item = JSONObject().put("id", id).put("pkg", pkg).put("app", label).put("at", at).put("score", score)
            .put("keys", JSONArray(r.keys)).put("cues", JSONArray(r.labels)).put("evidence", JSONArray(r.evidence))
            .put("advice", r.advice).put("link", verdict).put("host", host)
        val p = ctx.getSharedPreferences(PREFS, 0)
        synchronized(this) {
            val q = JSONArray(p.getString("queue", "[]"))
            q.put(item)
            p.edit().putString("queue", q.toString()).apply()
        }
        notify(ctx, id, label, score, r, verdict)
    }

    fun drain(ctx: Context): String {
        val p = ctx.getSharedPreferences(PREFS, 0)
        synchronized(this) {
            val s = p.getString("queue", "[]") ?: "[]"
            p.edit().putString("queue", "[]").apply()
            return s
        }
    }

    private fun notify(ctx: Context, id: String, label: String, score: Int, r: Cues.Result, verdict: String) {
        if (Build.VERSION.SDK_INT >= 33 &&
            ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return
        val nm = ctx.getSystemService(NotificationManager::class.java)
        if (nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(NotificationChannel(CHANNEL, "Suspicious messages", NotificationManager.IMPORTANCE_HIGH).apply {
                description = "A message in a connected app reads like a scam."
            })
        }
        val open = Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            .putExtra(EXTRA_ID, id)
        val pi = PendingIntent.getActivity(ctx, id.hashCode(), open, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        val why = when {
            verdict == "block" || verdict == "hold" -> "It links to a site on the scam list."
            r.labels.isNotEmpty() -> r.labels.first() + "."
            else -> "It reads like a scam."
        }
        val text = "$why ${r.advice.ifEmpty { "Do not reply or use the link." }}"
        nm.notify(id.hashCode(), NotificationCompat.Builder(ctx, CHANNEL).setSmallIcon(android.R.drawable.stat_sys_warning)
            .setContentTitle(if (score >= 75) "Scam message in $label" else "Suspicious message in $label")
            .setContentText(text).setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setPriority(NotificationCompat.PRIORITY_HIGH).setCategory(NotificationCompat.CATEGORY_MESSAGE)
            .setAutoCancel(true).setContentIntent(pi).build())
    }
}
