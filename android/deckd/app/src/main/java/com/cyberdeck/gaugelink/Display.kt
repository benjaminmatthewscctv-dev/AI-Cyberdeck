package com.cyberdeck.gaugelink

import java.io.BufferedInputStream
import java.io.IOException
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.Socket

/**
 * Where pictures and commands go. Three routes, all behaving the same for everything that shows something - mirroring, the second
 * screen, photos, text cards, display controls, notifications, the vehicle card:
 *  - USB: the display plugged straight into this phone;
 *  - DECKHUB: the display on the Pi's USB, taken over through deckhub's gauge-display service;
 *  - LINK: the Nano ESP32 inside the display (the gauge link), straight over WiFi - the phone's hotspot or the link's own
 *    Gauge-Link network. This is the one used in the car, where there is no Pi and no cable to the phone.
 * USB firmware updates stay USB-only; over the link the Nano does the update itself (GaugeLinkHttp).
 */
object Display {
    enum class Route { USB, DECKHUB, LINK }

    @Volatile var route = Route.USB

    private fun service(): FrameService? = when (route) {
        Route.USB -> null
        Route.DECKHUB -> Deckhub
        Route.LINK -> LinkFrames
    }

    val isOpen: Boolean get() = service()?.isOpen ?: GaugeLink.isOpen

    fun sendFrame(jpeg: ByteArray): GaugeLink.FrameResult =
        service()?.sendFrame(jpeg) ?: GaugeLink.sendFrame(jpeg)

    fun command(cmd: String, maxMs: Long = 1500, quietMs: Long = 250): String? {
        val s = service() ?: return GaugeLink.command(cmd, maxMs, quietMs)
        return s.command(cmd)
    }

    /** The display's firmware identity on whichever route is in use (null for firmware older than 1.0, or when not connected). */
    fun identify(): Identity? = Identity.parse(command("H", 1500, 200))
}

/**
 * The frame service protocol, spoken by deckhub's gauge-display service and by the gauge link (TCP 47830):
 *   HELLO,<deck token>\n        -> OK gauge-display <version> / OK gauge-link <version>   (the gauge is ours)
 *                                  !token (wrong token) / !busy: <why> (someone else has it)
 *   F<len>\n + JPEG             -> .  when it is on the gauge, !<reason> otherwise
 *   C<command>\n                -> the gauge's reply, its lines joined with " | "
 *   R\n / closing the socket    -> released: deckhub's desktop / the link's other clients get the gauge back
 *
 * One transaction at a time (`lock`), so a command's reply is never read as a frame's acknowledgement.
 */
open class FrameService(
    /** How messages name the other end: "deckhub", "the gauge link". */
    private val name: String,
    val port: Int,
    val defaultHosts: List<String>,
    /** Appended when nothing answers: what the user should check. */
    private val unreachableHint: String,
) {
    private val lock = Any()
    private var sock: Socket? = null
    private var input: BufferedInputStream? = null
    private var out: OutputStream? = null
    @Volatile var host: String? = null; private set
    /** What the other end said when it gave us the gauge, e.g. "OK gauge-link 0.3". */
    @Volatile var greeting: String? = null; private set

    /**
     * How to open the TCP connection. Null = a plain socket. The gauge link sets this: when the phone is on the link's own
     * Gauge-Link network (no internet), Android keeps mobile data as the default network and a plain socket to 192.168.4.1 goes
     * out over mobile data and never arrives - the socket has to be bound to the WiFi network.
     */
    @Volatile var connector: ((host: String, port: Int, timeoutMs: Int) -> Socket)? = null

    val isOpen: Boolean get() = sock.let { it != null && it.isConnected && !it.isClosed }

    /** Takes the gauge. Blocking: run it off the main thread. null = done, otherwise what went wrong, in words a user can act on. */
    fun connect(hosts: List<String>, token: String, timeoutMs: Int = 4000): String? = synchronized(lock) {
        closeLocked()
        if (token.isBlank()) return "enter the deck token first"
        var last = ""
        for (h in hosts) {
            try {
                val s = connector?.invoke(h, port, timeoutMs)
                        ?: Socket().also { it.connect(InetSocketAddress(h, port), timeoutMs) }
                s.tcpNoDelay = true; s.soTimeout = 6000
                val i = BufferedInputStream(s.getInputStream()); val o = s.getOutputStream()
                o.write("HELLO,$token\n".toByteArray()); o.flush()
                val reply = readLine(i)
                if (reply != null && reply.startsWith("OK")) { sock = s; input = i; out = o; host = h; greeting = reply; return null }
                runCatching { s.close() }
                return when {
                    reply == "!token" -> "$name did not accept that token"
                    reply != null && reply.startsWith("!busy") -> "$name is busy: ${reply.removePrefix("!busy").trimStart(':', ' ').ifBlank { "someone else has the gauge" }}"
                    else -> "$name answered: ${reply ?: "nothing"}"
                }
            } catch (e: Exception) {
                last = "$h: ${e.message?.take(40) ?: e.javaClass.simpleName}"
            }
        }
        "could not reach $name ($last) - $unreachableHint"
    }

    /** Gives the gauge back. */
    fun release() = synchronized(lock) {
        runCatching { out?.write("R\n".toByteArray()); out?.flush() }
        closeLocked()
    }

    fun sendFrame(jpeg: ByteArray): GaugeLink.FrameResult = synchronized(lock) {
        val t0 = System.currentTimeMillis()
        val o = out ?: return GaugeLink.FrameResult(false, 0, "not connected to $name")
        try {
            o.write("F${jpeg.size}\n".toByteArray()); o.write(jpeg); o.flush()
            val r = readLine(input!!) ?: throw IOException("$name closed the connection")
            if (r == ".") GaugeLink.FrameResult(true, System.currentTimeMillis() - t0)
            else {
                if (r.startsWith("!link")) closeLocked()                    // another device took the gauge
                GaugeLink.FrameResult(false, System.currentTimeMillis() - t0, r.trimStart('!'))
            }
        } catch (e: Exception) {
            closeLocked()
            GaugeLink.FrameResult(false, System.currentTimeMillis() - t0, "$name: ${e.message?.take(50) ?: "connection lost"}")
        }
    }

    fun command(cmd: String): String? = synchronized(lock) {
        val o = out ?: return null
        try {
            o.write("C$cmd\n".toByteArray()); o.flush()
            readLine(input!!)?.replace(" | ", "\n")
        } catch (e: Exception) { closeLocked(); null }
    }

    private fun closeLocked() {
        runCatching { sock?.close() }
        sock = null; input = null; out = null; host = null; greeting = null
    }

    // Long enough for the longest reply joined onto one line: `Ck` lists every channel (up to ~40 lines).
    private fun readLine(i: BufferedInputStream): String? {
        val sb = StringBuilder()
        while (sb.length < 16384) {
            val b = i.read()
            if (b < 0) return if (sb.isEmpty()) null else sb.toString()
            if (b == '\n'.code) return sb.toString().trimEnd('\r')
            sb.append(b.toChar())
        }
        return sb.toString()
    }
}

/** The display on deckhub (the Pi), reached as "deckhub" (Tailscale or the deck's WiFi), deckhub.local, or its Tailscale address. */
object Deckhub : FrameService("deckhub", 47830, listOf("deckhub", "deckhub.local", "100.100.233.56"),
                              "is this phone on the deck's WiFi or Tailscale?") {
    const val PORT = 47830
}

/**
 * The gauge link (the Nano ESP32 in the display), straight over WiFi. It joins the phone's hotspot when it can (then it is
 * gauge-link.local, or whatever address the hotspot gave it) and otherwise runs its own Gauge-Link network at 192.168.4.1.
 */
object LinkFrames : FrameService("the gauge link", 47830, listOf("gauge-link.local", "192.168.4.1"),
                                 "is the phone on the gauge's WiFi (Gauge-Link) or is the gauge on the phone's hotspot?")
