package com.cyberdeck.gaugelink

import android.content.Context
import android.net.Uri
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

/**
 * Where display firmware comes from: deckhub, over Tailscale - the same private server the app updates itself from. It serves
 *
 *   firmware/version.json   {"versionCode": 11, "versionName": "1.1", "bin": "DiaGauge-1.1.bin", "sha256": "...", "size": 263000, "notes": "..."}
 *   firmware/DiaGauge-1.1.bin
 *
 * tools/release-firmware.sh in this repository builds, hashes and publishes a release there. A downloaded image is checked against
 * the SHA-256, then kept on the phone, so the display can be updated or re-flashed in the field with no network at all.
 */
object DisplayFirmware {
    private val DEFAULT_URLS = listOf("http://deckhub:8110/firmware/version.json", "http://100.100.233.56:8110/firmware/version.json")
    private const val PREFS = "display_firmware"

    data class Release(val code: Int, val name: String, val binUrl: String, val sha256: String, val size: Long, val notes: String)

    /** The firmware address follows the app's own update address when one is set (same server, sibling folder). */
    private fun urls(ctx: Context): List<String> {
        val custom = Updater.customUrl(ctx)
        if (custom.isNotEmpty()) {
            val base = custom.substringBeforeLast("/gaugelink/", "")
            if (base.isNotEmpty()) return listOf("$base/firmware/version.json")
        }
        return DEFAULT_URLS
    }

    fun autoUpdate(ctx: Context): Boolean = ctx.getSharedPreferences(PREFS, 0).getBoolean("auto", false)
    fun setAutoUpdate(ctx: Context, on: Boolean) = ctx.getSharedPreferences(PREFS, 0).edit().putBoolean("auto", on).apply()

    private fun get(url: String, timeoutMs: Int = 6000): HttpURLConnection =
        (URL(url).openConnection() as HttpURLConnection).apply {
            connectTimeout = timeoutMs; readTimeout = timeoutMs * 3; setRequestProperty("Cache-Control", "no-cache")
        }

    /** The newest firmware published on deckhub. Blocking; throws with a readable message when deckhub cannot be reached. */
    fun check(ctx: Context): Release {
        var last: Exception? = null
        for (u in urls(ctx)) {
            try {
                val j = JSONObject(get(u).inputStream.bufferedReader().use { it.readText() })
                return Release(j.getInt("versionCode"), j.optString("versionName"), URL(URL(u), j.getString("bin")).toString(),
                               j.getString("sha256").lowercase(), j.optLong("size"), j.optString("notes"))
            } catch (e: Exception) { last = e }
        }
        throw IllegalStateException("could not reach deckhub for display firmware - is Tailscale on? (${last?.message?.take(60)})")
    }

    private fun dir(ctx: Context) = File(ctx.filesDir, "firmware").apply { mkdirs() }

    /** Downloads, checks the SHA-256, and keeps it as the phone's offline copy. Blocking. */
    fun download(ctx: Context, r: Release, progress: (Int) -> Unit): ByteArray {
        val c = get(r.binUrl, 10000)
        val total = c.contentLengthLong.takeIf { it > 0 } ?: r.size
        val md = MessageDigest.getInstance("SHA-256")
        val out = java.io.ByteArrayOutputStream()
        c.inputStream.use { input ->
            val buf = ByteArray(32 * 1024); var n: Int
            while (input.read(buf).also { n = it } > 0) {
                out.write(buf, 0, n); md.update(buf, 0, n)
                if (total > 0) progress((out.size() * 100L / total).toInt())
                if (out.size() > 4 * 1024 * 1024) throw IllegalStateException("download is far too large to be display firmware")
            }
        }
        val bytes = out.toByteArray()
        val hash = md.digest().joinToString("") { "%02x".format(it) }
        if (hash != r.sha256) throw IllegalStateException("the firmware download was corrupted (checksum mismatch) - try again")
        dir(ctx).listFiles()?.forEach { it.delete() }                         // keep only the newest, it is the one worth having offline
        File(dir(ctx), "firmware.bin").writeBytes(bytes)
        File(dir(ctx), "firmware.json").writeText(JSONObject().put("versionCode", r.code).put("versionName", r.name).put("sha256", r.sha256).toString())
        return bytes
    }

    /** The copy kept on the phone from the last download, for re-flashing without a network. */
    fun cached(ctx: Context): Pair<Release, ByteArray>? {
        val bin = File(dir(ctx), "firmware.bin"); val meta = File(dir(ctx), "firmware.json")
        if (!bin.exists() || !meta.exists()) return null
        return runCatching {
            val j = JSONObject(meta.readText()); val bytes = bin.readBytes()
            val hash = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }
            if (hash != j.getString("sha256")) return null                    // a damaged copy is worse than none
            Release(j.getInt("versionCode"), j.optString("versionName"), "", hash, bytes.size.toLong(), "") to bytes
        }.getOrNull()
    }

    /** A firmware file the user picked (from Downloads, a shared file, ...). */
    fun read(ctx: Context, uri: Uri): ByteArray {
        val bytes = ctx.contentResolver.openInputStream(uri)?.use { input ->
            val out = java.io.ByteArrayOutputStream(); val buf = ByteArray(32 * 1024); var n: Int
            while (input.read(buf).also { n = it } > 0) {
                out.write(buf, 0, n)
                if (out.size() > 4 * 1024 * 1024) throw IllegalStateException("that file is far too large to be display firmware")
            }
            out.toByteArray()
        } ?: throw IllegalStateException("could not open that file")
        return bytes
    }
}
