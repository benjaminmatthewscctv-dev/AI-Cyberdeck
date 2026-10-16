package com.cyberdeck.deckd

import android.content.Context
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

/**
 * The cyberdeck app on the Pi 5 (pi/cyberdeck/cyberdeck.py, :8130): the deck's state, its reserved programs, and the phone's
 * sensor feed. The address and token are the same "deckhub" settings the Gauge Display screen keeps (host blank = the Pi's
 * Tailscale address); the token goes as X-Deck-Token on anything that writes.
 */
object DeckApi {
    const val DEFAULT_HOST = "100.100.233.56"
    const val PORT = 8130

    fun host(ctx: Context): String = ctx.getSharedPreferences("deckhub", 0).getString("host", "")?.trim().orEmpty().ifBlank { DEFAULT_HOST }
    fun token(ctx: Context): String = ctx.getSharedPreferences("deckhub", 0).getString("token", "")?.trim().orEmpty()
    fun base(ctx: Context) = "http://${host(ctx)}:$PORT"

    class Reply(val code: Int, val body: String) { val json: JSONObject get() = runCatching { JSONObject(body) }.getOrDefault(JSONObject()) }

    fun get(ctx: Context, path: String, timeoutMs: Int = 4000): Reply = request(ctx, "GET", path, null, timeoutMs)

    fun post(ctx: Context, path: String, json: JSONObject?, timeoutMs: Int = 6000): Reply = request(ctx, "POST", path, json, timeoutMs)

    /**
     * The configured address first; then the addresses the Pi reported over Bluetooth (through DeckNet when joined); then the
     * request carried over Bluetooth itself. Small requests only go the Bluetooth way (state, programs, sensors, routes).
     */
    private fun request(ctx: Context, method: String, path: String, json: JSONObject?, timeoutMs: Int): Reply {
        val tried = ArrayList<String>()
        val bases = listOf(base(ctx)) + BtLink.hosts().map { "http://$it:$PORT" }.filter { it != base(ctx) }
        var last: Exception? = null
        for (b in bases) {
            tried.add(b)
            try { return direct(ctx, b, method, path, json, if (b == base(ctx)) timeoutMs else timeoutMs.coerceAtMost(3000)) } catch (e: Exception) { last = e }
        }
        BtLink.http(method, path, json, timeoutMs.toLong().coerceAtLeast(4000))?.let { return it }
        throw last ?: IllegalStateException("deck not reachable (${tried.joinToString()})")
    }

    private fun direct(ctx: Context, base: String, method: String, path: String, json: JSONObject?, timeoutMs: Int): Reply {
        val url = URL(base + path)
        val net = BtLink.deckNetwork
        val c = ((if (net != null && base.contains("10.42.0.1")) net.openConnection(url) else url.openConnection()) as HttpURLConnection).apply {
            requestMethod = method; connectTimeout = timeoutMs; readTimeout = timeoutMs; useCaches = false
            setRequestProperty("Accept", "application/json")
            token(ctx).takeIf { it.isNotBlank() }?.let { setRequestProperty("X-Deck-Token", it) }
            if (json != null) { doOutput = true; setRequestProperty("Content-Type", "application/json"); outputStream.use { it.write(json.toString().toByteArray()) } }
        }
        return try {
            val code = c.responseCode
            val body = (if (code < 400) c.inputStream else c.errorStream)?.bufferedReader()?.readText().orEmpty()
            Reply(code, body)
        } finally { c.disconnect() }
    }

    /** Every address the deck might answer on, best first: the configured one, then what the Pi reported over Bluetooth. */
    fun candidates(ctx: Context): List<String> = (listOf(base(ctx)) + BtLink.hosts().map { "http://$it:$PORT" }).distinct()

    /** The first address that answers /state, probed quickly (blocking: call off the main thread); null when none does. */
    fun reachableBase(ctx: Context, timeoutMs: Int = 2500): String? {
        for (b in candidates(ctx)) { try { if (direct(ctx, b, "GET", "/state", null, timeoutMs).code == 200) return b } catch (_: Exception) {} }
        return null
    }

    /** The deck's live state (/state): radar, nav, programs, links. */
    fun state(ctx: Context): JSONObject = get(ctx, "/state").json

    fun programs(ctx: Context): JSONObject = get(ctx, "/programs").json.optJSONObject("programs") ?: JSONObject()

    fun program(ctx: Context, name: String, start: Boolean): Reply = post(ctx, "/programs/$name/${if (start) "start" else "stop"}", JSONObject())

    fun phoneSensors(ctx: Context, body: JSONObject): Reply = post(ctx, "/phone/sensors", body, 3000)
}
