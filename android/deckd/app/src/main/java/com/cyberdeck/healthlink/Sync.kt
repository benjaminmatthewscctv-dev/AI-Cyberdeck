package com.cyberdeck.healthlink

import android.content.Context
import android.content.SharedPreferences
import android.os.Build
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import java.time.Duration
import java.time.Instant
import java.util.concurrent.TimeUnit
import java.util.zip.GZIPInputStream
import java.util.zip.GZIPOutputStream

/** Settings and the last result, in one private SharedPreferences file. */
class Prefs(context: Context) {
    val p: SharedPreferences = context.getSharedPreferences("healthlink", Context.MODE_PRIVATE)
    var deckUrl: String get() = normalize(p.getString("deck_url", DEFAULT_DECK)!!); set(v) = p.edit().putString("deck_url", normalize(v)).apply()
    var pcUrl: String get() = normalize(p.getString("pc_url", "")!!); set(v) = p.edit().putString("pc_url", normalize(v)).apply()
    var token: String get() = p.getString("token", "")!!; set(v) = p.edit().putString("token", v.trim()).apply()
    var auto: Boolean get() = p.getBoolean("auto", true); set(v) = p.edit().putBoolean("auto", v).apply()
    var changesToken: String? get() = p.getString("changes_token", null); set(v) = p.edit().putString("changes_token", v).apply()
    var tokenTypes: String get() = p.getString("token_types", "")!!; set(v) = p.edit().putString("token_types", v).apply()
    var nextSeq: Long get() = p.getLong("next_seq", 1); set(v) = p.edit().putLong("next_seq", v).apply()
    fun acked(url: String) = p.getLong("acked_" + key(url), 0)
    fun setAcked(url: String, seq: Long) = p.edit().putLong("acked_" + key(url), seq).apply()
    var lastRun: String get() = p.getString("last_run", "never")!!; set(v) = p.edit().putString("last_run", v).apply()
    var lastHr: String get() = p.getString("last_hr", "")!!; set(v) = p.edit().putString("last_hr", v).apply()
    val destinations: List<String> get() = listOf(deckUrl, pcUrl).filter { it.isNotBlank() }

    companion object {
        const val DEFAULT_DECK = "http://100.100.233.56:8002"     // deckhub's Tailscale address, health-ingest

        /** "100.100.233.56" or "deckhub:8002/" -> "http://100.100.233.56:8002": a missing scheme made URL() throw MalformedURLException. */
        fun normalize(raw: String): String {
            var u = raw.trim().trimEnd('/')
            if (u.isEmpty()) return ""
            if (!u.contains("://")) u = "http://$u"
            val hostPart = u.substringAfter("://").substringBefore('/')
            if (!hostPart.contains(':')) u = u.replaceFirst(hostPart, "$hostPart:8002")
            return u
        }
        fun key(url: String): String = MessageDigest.getInstance("SHA-256").digest(url.toByteArray()).take(6).joinToString("") { "%02x".format(it) }
    }
}

/**
 * The outbox: every batch of items is written to a gzip file first and deleted only once every destination has taken it, so
 * readings survive the phone being offline, the deck being off, or the app being killed mid-upload.
 */
class Outbox(context: Context, private val prefs: Prefs) {
    private val dir = File(context.filesDir, "outbox").apply { mkdirs() }
    fun batches(): List<Pair<Long, File>> =
        dir.listFiles().orEmpty().mapNotNull { f -> f.name.removeSuffix(".json.gz").toLongOrNull()?.let { it to f } }.sortedBy { it.first }

    fun add(items: List<JSONObject>) {
        items.chunked(5000).forEach { chunk ->
            val seq = prefs.nextSeq
            val tmp = File(dir, "$seq.tmp")
            GZIPOutputStream(tmp.outputStream()).bufferedWriter().use { it.write(JSONArray(chunk).toString()) }
            tmp.renameTo(File(dir, "$seq.json.gz")); prefs.nextSeq = seq + 1
        }
    }

    fun read(f: File): JSONArray = JSONArray(GZIPInputStream(f.inputStream()).bufferedReader().use { it.readText() })
    fun pending(): Int = batches().size
    /** Deletes what every destination has; what the deck has but an extra destination still lacks is kept a week at most, so a
     *  second address that never answers cannot make the outbox grow without end. */
    fun dropAckedBy(urls: List<String>) {
        val low = urls.minOfOrNull { prefs.acked(it) } ?: return
        val deck = urls.firstOrNull()?.let { prefs.acked(it) } ?: 0
        val weekAgo = System.currentTimeMillis() - 7L * 24 * 3600 * 1000
        batches().filter { it.first <= low || (it.first <= deck && it.second.lastModified() < weekAgo) }.forEach { it.second.delete() }
    }
}

object Sync {
    private val lock = Mutex()
    private const val FIRST_DAYS = 30L          // the first sync reaches back this far (Health Connect's own limit without history access)

    /** One sync: collect what is new in Health Connect into the outbox, then send the outbox to every destination. */
    suspend fun run(context: Context, why: String): String = lock.withLock {
        withContext(Dispatchers.IO) {
            val prefs = Prefs(context); val outbox = Outbox(context, prefs)
            val lines = mutableListOf<String>()
            val collected = try { collect(context, prefs, outbox) } catch (e: SecurityException) {
                "Health Connect refused the read (${e.message?.take(80)}) - open the app and grant access"
            } catch (e: Exception) { "reading Health Connect failed: ${e.javaClass.simpleName} ${e.message?.take(80)}" }
            lines += collected
            for (url in prefs.destinations) lines += send(url, prefs, outbox)
            outbox.dropAckedBy(prefs.destinations)
            val summary = "%s (%s): %s".format(Instant.now().toString().take(19).replace('T', ' '), why, lines.joinToString("; "))
            prefs.lastRun = summary
            summary
        }
    }

    private suspend fun collect(context: Context, prefs: Prefs, outbox: Outbox): String {
        val c = HealthData.client(context)
        val granted = c.permissionController.getGrantedPermissions()
        val kinds = HealthData.grantedTypes(granted)
        if (kinds.isEmpty()) return "no Health Connect access granted yet"
        val kindsKey = kinds.map { it.simpleName ?: "" }.sorted().joinToString(",")
        val items = mutableListOf<JSONObject>()
        var total = 0; var latestHr: JSONObject? = null
        val sink: (JSONObject) -> Unit = { o ->
            items += o; total++
            if (o.optString("type") == "heart_rate" && o.optLong("t") > (latestHr?.optLong("t") ?: 0)) latestHr = o
            if (items.size >= 5000) { outbox.add(items.toList()); items.clear() }
        }
        var token = prefs.changesToken
        var how: String
        if (token == null || prefs.tokenTypes != kindsKey) {
            // First sync (or the granted types changed): take a token first so nothing slips between it and the read.
            token = HealthData.changesToken(c, kinds)
            val from = Instant.now().minus(Duration.ofDays(FIRST_DAYS))
            HealthData.readRange(c, kinds, from, Instant.now(), sink)
            how = "first sync from ${FIRST_DAYS} days back"
        } else {
            val ch = HealthData.readChanges(c, token, sink)
            if (ch.expired) {                                   // not used for 30 days: start again from a fresh read
                prefs.changesToken = null; prefs.tokenTypes = ""
                outbox.add(items); return collect(context, prefs, outbox)
            }
            token = ch.token; how = "changes"
        }
        outbox.add(items)
        prefs.changesToken = token; prefs.tokenTypes = kindsKey
        latestHr?.let { prefs.lastHr = "${it.optLong("v")} bpm at ${Instant.ofEpochMilli(it.optLong("t")).toString().take(16).replace('T', ' ')} UTC" }
        return "$how: $total new readings"
    }

    private fun send(url: String, prefs: Prefs, outbox: Outbox): String {
        if (prefs.token.isBlank()) return "$url: no deck token set"
        var sent = 0; var stored = 0
        for ((seq, f) in outbox.batches()) {
            if (seq <= prefs.acked(url)) continue
            val body = JSONObject().put("phone", "${Build.MANUFACTURER} ${Build.MODEL}").put("items", outbox.read(f))
            val bytes = java.io.ByteArrayOutputStream().also { b -> GZIPOutputStream(b).use { it.write(body.toString().toByteArray()) } }.toByteArray()
            try {
                val con = (URL(url.trimEnd('/') + "/api/health/ingest").openConnection() as HttpURLConnection).apply {
                    requestMethod = "POST"; doOutput = true; connectTimeout = 8000; readTimeout = 30000
                    setRequestProperty("Content-Type", "application/json"); setRequestProperty("Content-Encoding", "gzip")
                    setRequestProperty("X-Deck-Token", prefs.token)
                }
                con.outputStream.use { it.write(bytes) }
                val code = con.responseCode
                if (code != 200) return "$url: HTTP $code ${if (code == 401) "(deck token wrong)" else ""} after $sent batches"
                stored += JSONObject(con.inputStream.bufferedReader().use { it.readText() }).optInt("stored")
                prefs.setAcked(url, seq); sent++
            } catch (e: Exception) {
                return "$url: not reachable (${e.javaClass.simpleName}) - Tailscale on? ${sent} batches sent, rest kept"
            }
        }
        return if (sent == 0) "$url: up to date" else "$url: $sent batches, $stored readings stored"
    }

    fun schedule(context: Context, on: Boolean) {
        val wm = WorkManager.getInstance(context)
        if (!on) { wm.cancelUniqueWork("sync"); return }
        val req = PeriodicWorkRequestBuilder<SyncWorker>(15, TimeUnit.MINUTES)
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .build()
        wm.enqueueUniquePeriodicWork("sync", ExistingPeriodicWorkPolicy.UPDATE, req)
    }
}

class SyncWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        Sync.run(applicationContext, "background")
        return Result.success()                                 // failures are shown in the app; the next run retries anyway
    }
}
