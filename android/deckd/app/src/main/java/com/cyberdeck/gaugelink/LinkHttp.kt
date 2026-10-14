package com.cyberdeck.gaugelink

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.ConnectException
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.NoRouteToHostException
import java.net.Socket
import java.net.SocketTimeoutException
import java.net.URL
import java.net.UnknownHostException
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * Reaching the gauge link (the Nano ESP32 in the display) over WiFi, and its HTTP API (port 80, DiaGauge-FX link/gauge_link):
 *
 *   GET  /status                     {"link":"0.3","wifi_mode":"sta","ssid":..,"ip":..,"display":{"version":..,"code":..},
 *                                     "job":{"running":true,"state":"...","percent":42}, ...}
 *   POST /display/flash              raw .bin body -> 202 {"ok":true,"message":".. follow /status"}; the Nano updates the display
 *   POST /display/flash-bootloader   the same, straight through the display's ROM bootloader
 *   POST /display/recover | /display/reset                             -> 202, follow /status
 *   POST /link/update                raw .bin of the Nano's own sketch -> 200, then it restarts
 * Every request carries the deck token as X-Deck-Token. Errors come back as {"ok":false,"message":"..."}: 403 wrong token,
 * 409 busy, 400 the image was refused.
 */
object GaugeLinkHttp {
    private val IPV4 = Regex("""\d{1,3}(\.\d{1,3}){3}""")

    // ---------------------------------------------------------------- which network

    /**
     * The network to reach `host` on. On the link's own Gauge-Link network there is no internet, so Android keeps mobile data as
     * its default network and anything not bound to the WiFi goes out over mobile data - 192.168.4.1 "does not answer". So:
     * an address inside the WiFi's subnet, or a name (gauge-link.local), goes through the WiFi network; an address outside it -
     * the gauge on this phone's own hotspot - uses the default routing, which reaches hotspot clients directly.
     */
    fun networkFor(ctx: Context, host: String): Network? {
        val cm = ctx.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        @Suppress("DEPRECATION")
        val wifi = cm.allNetworks.firstOrNull { cm.getNetworkCapabilities(it)?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true }
                   ?: return null
        val literal = IPV4.matches(host) || host.contains(':')
        if (!literal) return wifi
        val addr = runCatching { InetAddress.getByName(host) }.getOrNull() ?: return null
        val inSubnet = cm.getLinkProperties(wifi)?.linkAddresses?.any { la ->
            val a = la.address.address; val b = addr.address
            if (a.size != b.size) return@any false
            var bits = la.prefixLength
            for (i in a.indices) {
                if (bits <= 0) break
                val mask = if (bits >= 8) 0xff else (0xff shl (8 - bits)) and 0xff
                if ((a[i].toInt() and mask) != (b[i].toInt() and mask)) return@any false
                bits -= 8
            }
            true
        } == true
        return if (inSubnet) wifi else null
    }

    /** A connected socket to host:port on the right network (see networkFor). Used by LinkFrames. */
    fun socket(ctx: Context, host: String, port: Int, timeoutMs: Int): Socket {
        val net = networkFor(ctx, host)
        if (net == null) return Socket().also { it.connect(InetSocketAddress(host, port), timeoutMs) }
        val addr = net.getAllByName(host).first()
        return net.socketFactory.createSocket().also { it.connect(InetSocketAddress(addr, port), timeoutMs) }
    }

    /**
     * Looks for the link's `_gaugelink._tcp` service with mDNS (NSD), for when it is on this phone's hotspot under an address
     * nobody told us and gauge-link.local does not resolve. Blocking, at most `timeoutMs`. null = not found.
     */
    @Suppress("DEPRECATION")
    fun discover(ctx: Context, timeoutMs: Long = 5000): String? {
        val nsd = ctx.getSystemService(Context.NSD_SERVICE) as? NsdManager ?: return null
        val done = CountDownLatch(1)
        var found: String? = null
        val listener = object : NsdManager.DiscoveryListener {
            override fun onStartDiscoveryFailed(serviceType: String?, errorCode: Int) { done.countDown() }
            override fun onStopDiscoveryFailed(serviceType: String?, errorCode: Int) {}
            override fun onDiscoveryStarted(serviceType: String?) {}
            override fun onDiscoveryStopped(serviceType: String?) {}
            override fun onServiceLost(serviceInfo: NsdServiceInfo?) {}
            override fun onServiceFound(info: NsdServiceInfo) {
                runCatching {
                    nsd.resolveService(info, object : NsdManager.ResolveListener {
                        override fun onResolveFailed(serviceInfo: NsdServiceInfo?, errorCode: Int) {}
                        override fun onServiceResolved(r: NsdServiceInfo) {
                            r.host?.hostAddress?.let { if (found == null) { found = it; done.countDown() } }
                        }
                    })
                }
            }
        }
        return try {
            nsd.discoverServices("_gaugelink._tcp", NsdManager.PROTOCOL_DNS_SD, listener)
            done.await(timeoutMs, TimeUnit.MILLISECONDS)
            found
        } catch (e: Exception) { null }
        finally { runCatching { nsd.stopServiceDiscovery(listener) } }
    }

    // ---------------------------------------------------------------- requests

    class LinkException(message: String) : Exception(message)

    data class Reply(val code: Int, val message: String, val json: JSONObject?)

    private fun open(ctx: Context, host: String, path: String, timeoutMs: Int): HttpURLConnection {
        val url = URL("http://$host$path")
        val net = networkFor(ctx, host)
        return ((net?.openConnection(url) ?: url.openConnection()) as HttpURLConnection).apply {
            connectTimeout = minOf(5000, timeoutMs); readTimeout = timeoutMs; useCaches = false
            setRequestProperty("Cache-Control", "no-cache")
        }
    }

    private fun unreachable(host: String, e: Exception) = LinkException(
        "could not reach the gauge link at $host (${e.message?.take(50) ?: e.javaClass.simpleName}) - is the phone on the gauge's WiFi " +
        "(Gauge-Link) or is the gauge on the phone's hotspot?")

    /** What an error reply means, in words a user can act on. */
    private fun explain(code: Int, message: String): String = when (code) {
        403 -> "the gauge link did not accept the deck token - use the DECK_TOKEN from its arduino_secrets.h"
        409 -> "the gauge link is busy: ${message.ifBlank { "another job or a PC on its USB port" }} - wait for it to finish and try again"
        404 -> "the gauge link does not know that request (${message.ifBlank { "not found" }}) - update the link's firmware"
        in 400..499 -> "the gauge link refused it: ${message.ifBlank { "error $code" }}"
        else -> "the gauge link had a problem: ${message.ifBlank { "error $code" }}"
    }

    private fun readReply(c: HttpURLConnection): Reply {
        val code = c.responseCode
        val text = runCatching { (if (code < 400) c.inputStream else c.errorStream)?.bufferedReader()?.use { it.readText() } }.getOrNull().orEmpty()
        val j = runCatching { JSONObject(text) }.getOrNull()
        val msg = j?.optString("message").orEmpty().ifBlank { text.take(120) }
        return Reply(code, msg, j)
    }

    /** GET /status. Blocking; throws LinkException with a readable message. */
    fun status(ctx: Context, host: String, timeoutMs: Int = 6000): JSONObject {
        val c = open(ctx, host, "/status", timeoutMs)
        try {
            val r = readReply(c)
            if (r.code != 200 || r.json == null) throw LinkException(explain(r.code, r.message))
            return r.json
        } catch (e: LinkException) { throw e }
        catch (e: Exception) { throw unreachable(host, e) }
        finally { c.disconnect() }
    }

    /**
     * POST with the deck token and an optional raw body, streamed (setFixedLengthStreamingMode: the Nano sizes its buffer and
     * Update.begin from Content-Length, and a 1 MB image is never copied into another buffer here). `progress(percent)` as it goes.
     * Returns the reply for 2xx; throws LinkException with a readable message otherwise.
     */
    fun post(ctx: Context, host: String, path: String, token: String, body: ByteArray? = null, timeoutMs: Int = 60_000,
             progress: (Int) -> Unit = {}): Reply {
        if (token.isBlank()) throw LinkException("enter the deck token first")
        val c = open(ctx, host, path, timeoutMs)
        try {
            c.requestMethod = "POST"; c.doOutput = true
            c.setRequestProperty("X-Deck-Token", token)
            c.setRequestProperty("Content-Type", "application/octet-stream")
            val data = body ?: ByteArray(0)
            c.setFixedLengthStreamingMode(data.size)
            var sent = 0
            try {
                c.outputStream.use { o ->
                    while (sent < data.size) {
                        val n = minOf(8192, data.size - sent)
                        o.write(data, sent, n); sent += n
                        progress((sent * 100L / data.size).toInt())
                    }
                }
            } catch (e: IOException) {
                if (sent == 0 && (e is ConnectException || e is UnknownHostException || e is NoRouteToHostException || e is SocketTimeoutException))
                    throw unreachable(host, e)
                // the Nano may answer a refusal (wrong token, busy) before the whole body is in, and close
                val r = runCatching { readReply(c) }.getOrNull()
                if (r != null && r.code >= 300) throw LinkException(explain(r.code, r.message))
                throw LinkException("the upload to the gauge link broke off (${e.message?.take(50)}) - nothing was changed; try again")
            }
            val r = readReply(c)
            if (r.code >= 300) throw LinkException(explain(r.code, r.message))
            return r
        } catch (e: LinkException) { throw e }
        catch (e: SocketTimeoutException) {
            throw LinkException("the gauge link did not answer in time - check /status: it may still be working")
        } catch (e: Exception) { throw unreachable(host, e) }
        finally { c.disconnect() }
    }

    /** A firmware file from any http(s) address - e.g. a build served from the PC over Tailscale or the LAN. Blocking. */
    fun download(url: String, limit: Int = 4 * 1024 * 1024, progress: (Int) -> Unit = {}): ByteArray {
        val u = url.trim().let { if (it.contains("://")) it else "http://$it" }
        val c = try { (URL(u).openConnection() as HttpURLConnection).apply { connectTimeout = 8000; readTimeout = 20000; useCaches = false } }
                catch (e: Exception) { throw LinkException("that is not a web address: ${e.message?.take(60)}") }
        try {
            val code = c.responseCode
            if (code != 200) throw LinkException("the server answered $code for that address - check the path")
            val total = c.contentLengthLong
            val out = ByteArrayOutputStream()
            c.inputStream.use { input ->
                val buf = ByteArray(32 * 1024); var n: Int
                while (input.read(buf).also { n = it } > 0) {
                    out.write(buf, 0, n)
                    if (out.size() > limit) throw LinkException("that download is far too large to be firmware")
                    if (total > 0) progress((out.size() * 100L / total).toInt())
                }
            }
            return out.toByteArray()
        } catch (e: LinkException) { throw e }
        catch (e: Exception) {
            throw LinkException("could not download it (${e.message?.take(60) ?: e.javaClass.simpleName}) - is the PC's server running, " +
                                "and is this phone on the same network or Tailscale?")
        } finally { c.disconnect() }
    }

    // ---------------------------------------------------------------- reading /status

    data class Status(val link: String, val wifiMode: String, val ssid: String, val ip: String, val displayVersion: String,
                      val displayCode: Int, val jobRunning: Boolean, val jobState: String, val jobPercent: Int, val frameOwner: String) {
        fun summary(): String = buildList {
            add("link ${link.ifBlank { "?" }}")
            if (wifiMode.isNotBlank()) add(wifiMode)
            if (ssid.isNotBlank()) add(ssid)
            if (ip.isNotBlank() && ip != "0.0.0.0") add(ip)
            add(if (displayVersion.isNotBlank()) "display $displayVersion (build $displayCode)" else "display version not known yet")
        }.joinToString("  ·  ")
    }

    /** Defensive: 0.2 nests ssid/ip under "wifi", 0.3 adds them at the top; anything missing reads as blank. */
    fun parseStatus(j: JSONObject): Status {
        val wifi = j.optJSONObject("wifi")
        fun s(k: String) = j.optString(k, "").ifBlank { wifi?.optString(k, "").orEmpty() }
        val d = j.optJSONObject("display"); val job = j.optJSONObject("job")
        return Status(
            link = j.optString("link", ""), wifiMode = s("wifi_mode"), ssid = s("ssid"), ip = s("ip"),
            displayVersion = d?.optString("version", "").orEmpty(), displayCode = d?.optInt("code", 0) ?: 0,
            jobRunning = job?.optBoolean("running", false) ?: false, jobState = job?.optString("state", "").orEmpty(),
            jobPercent = job?.optInt("percent", -1) ?: -1, frameOwner = j.optString("frame_owner", "").ifBlank { j.optString("owner", "") })
    }

    /** A finished job's state that means the display is running (new or restored) firmware again. */
    fun jobSucceeded(state: String): Boolean =
        state.contains("is back, running") || state.startsWith("restored") || state.startsWith("the display runs")

    /** An ESP32 application image (what arduino-cli writes as gauge_link.ino.bin) - not the display's, not a merged/bootloader image. */
    fun linkImageProblem(img: ByteArray): String? {
        if (img.size < 64 * 1024) return "that file is too small to be the link's firmware (${img.size / 1024} KB)"
        if (img.size > 4 * 1024 * 1024) return "that file is too large for the link (${img.size / 1024} KB)"
        if (FirmwareImage.problem(img) == null) return "that is display firmware - send it with \"Send to the display\" instead"
        if (img[0] != 0xE9.toByte()) return "that is not an ESP32 application image (pick gauge_link.ino.bin)"
        // a merged image (bootloader + partition table + app) also starts with 0xE9; its partition table sits at 0x8000
        if (img.size > 0x8002 && img[0x8000] == 0xAA.toByte() && img[0x8001] == 0x50.toByte())
            return "that is the merged image (bootloader and all) - pick gauge_link.ino.bin, the sketch alone"
        return null
    }
}
