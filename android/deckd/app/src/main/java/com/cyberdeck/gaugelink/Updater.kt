package com.cyberdeck.gaugelink

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.net.Uri
import android.os.Build
import android.provider.Settings
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

/**
 * Updates over the internet, from the Pi (deckhub) on your tailnet - private, nothing public. The phone reaches it through the
 * Tailscale app. deckhub serves two files:
 *
 *   version.json   {"versionCode": 3, "versionName": "1.2", "apk": "GaugeLink-1.2.apk", "sha256": "...", "notes": "..."}
 *   GaugeLink-1.2.apk
 *
 * The download is checked against the SHA-256 in version.json, and Android itself refuses any APK not signed with the same key as the
 * installed app, so a wrong or tampered file cannot be installed. The first update shows Android's install prompt; once this app has
 * installed itself, Android 12 and later let later updates go through without one.
 */
object Updater {
    // MagicDNS name first; the tailnet address as a fallback for phones where short names do not resolve
    val DEFAULT_URLS = listOf("http://deckhub:8110/gaugelink/version.json", "http://100.100.233.56:8110/gaugelink/version.json")
    val IS_DEV = BuildConfig.APPLICATION_ID != "com.cyberdeck.gaugelink"

    /**
     * The dev build has its own channel (release-dev.sh publishes it): served by the cyberdeck app on :8130/update/ at every
     * address the deck answers on (hotspot, DeckNet, Tailscale), and by deckhub's update server as gaugelink-dev. Every dev
     * build is signed with the same debug key on the build PC, so Android lets them install over each other.
     */
    fun urls(ctx: Context): List<String> =
        if (IS_DEV) com.cyberdeck.deckd.DeckApi.candidates(ctx).map { "$it/update/version.json" } + listOf("http://deckhub:8110/gaugelink-dev/version.json", "http://100.100.233.56:8110/gaugelink-dev/version.json")
        else DEFAULT_URLS
    private const val PREFS = "updates"

    data class Release(val code: Int, val name: String, val apkUrl: String, val sha256: String, val notes: String)

    @Volatile var lastResult: String? = null

    fun customUrl(ctx: Context): String = ctx.getSharedPreferences(PREFS, 0).getString("url", "") ?: ""
    fun setCustomUrl(ctx: Context, url: String) = ctx.getSharedPreferences(PREFS, 0).edit().putString("url", url.trim()).apply()
    fun lastCheck(ctx: Context): Long = ctx.getSharedPreferences(PREFS, 0).getLong("checked", 0)

    private fun get(url: String, timeoutMs: Int = 6000): HttpURLConnection =
        (URL(url).openConnection() as HttpURLConnection).apply {
            connectTimeout = timeoutMs; readTimeout = timeoutMs * 3; setRequestProperty("Cache-Control", "no-cache")
        }

    /** The newest release on the server if it is newer than this app, null if this app is up to date. Blocking: call off the main thread. */
    fun check(ctx: Context): Release? {
        val urls = customUrl(ctx).let { if (it.isNotEmpty()) listOf(it) else urls(ctx) }
        var last: Exception? = null
        for (u in urls) {
            try {
                val c = get(u)
                val text = c.inputStream.bufferedReader().use { it.readText() }
                val j = JSONObject(text)
                val r = Release(j.getInt("versionCode"), j.optString("versionName"), URL(URL(u), j.getString("apk")).toString(),
                                j.getString("sha256").lowercase(), j.optString("notes"))
                ctx.getSharedPreferences(PREFS, 0).edit().putLong("checked", System.currentTimeMillis()).apply()
                return if (r.code > BuildConfig.VERSION_CODE) r else null
            } catch (e: Exception) { last = e }
        }
        throw IllegalStateException((if (IS_DEV) "could not reach the deck's dev channel" else "could not reach deckhub - is Tailscale on?") + " (${last?.message?.take(60)})")
    }

    /** Downloads the release and checks its SHA-256. Blocking: call off the main thread. */
    fun download(ctx: Context, r: Release, progress: (Int) -> Unit): File {
        val out = File(ctx.cacheDir, "update.apk")
        val c = get(r.apkUrl, 10000)
        val total = c.contentLengthLong
        val md = MessageDigest.getInstance("SHA-256")
        c.inputStream.use { input ->
            out.outputStream().use { o ->
                val buf = ByteArray(64 * 1024); var n: Int; var got = 0L
                while (input.read(buf).also { n = it } > 0) {
                    o.write(buf, 0, n); md.update(buf, 0, n); got += n
                    if (total > 0) progress((got * 100 / total).toInt())
                }
            }
        }
        val hash = md.digest().joinToString("") { "%02x".format(it) }
        if (hash != r.sha256) { out.delete(); throw IllegalStateException("download was corrupted (checksum mismatch) - try again") }
        return out
    }

    /** Android asks once whether this app may install updates; true when it already may. */
    fun canInstall(ctx: Context): Boolean = ctx.packageManager.canRequestPackageInstalls()

    fun openInstallPermission(ctx: Context) =
        ctx.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${ctx.packageName}"))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))

    fun install(ctx: Context, apk: File) {
        val pi = ctx.packageManager.packageInstaller
        val params = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
        params.setAppPackageName(ctx.packageName)
        if (Build.VERSION.SDK_INT >= 31) params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED)
        val id = pi.createSession(params)
        pi.openSession(id).use { s ->
            s.openWrite("base.apk", 0, apk.length()).use { o -> apk.inputStream().use { it.copyTo(o) }; s.fsync(o) }
            val flags = PendingIntent.FLAG_UPDATE_CURRENT or (if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0)
            val done = PendingIntent.getBroadcast(ctx, id, Intent(ctx, InstallResultReceiver::class.java), flags)
            s.commit(done.intentSender)
        }
    }
}

/** Android reports the install's outcome here; if it needs the user to confirm, its prompt is shown. */
class InstallResultReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        when (val status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)) {
            PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                @Suppress("DEPRECATION")
                val confirm: Intent? = if (Build.VERSION.SDK_INT >= 33) intent.getParcelableExtra(Intent.EXTRA_INTENT, Intent::class.java)
                                       else intent.getParcelableExtra(Intent.EXTRA_INTENT)
                confirm?.let { context.startActivity(it.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
                Updater.lastResult = "waiting for you to confirm the update"
            }
            PackageInstaller.STATUS_SUCCESS -> Updater.lastResult = "updated"
            else -> Updater.lastResult = "update failed (${status}): ${intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE)}"
        }
    }
}
