package com.cyberdeck.gaugelink

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.BufferedInputStream
import java.net.ServerSocket
import java.util.concurrent.CopyOnWriteArrayList
import kotlin.concurrent.thread

/**
 * The deckhub route against a stand-in for gauge-display.py on deckhub (same protocol: HELLO,<token> / F<len>+JPEG / C<cmd> / R).
 * The fake listens on a free local port; Deckhub is pointed at it through a "host:port"-free trick - the port is fixed in Deckhub, so
 * the fake binds PORT on the loopback address when it is free, and the test is skipped otherwise.
 */
class DeckhubTest {
    private var server: ServerSocket? = null
    private val seen = CopyOnWriteArrayList<String>()
    @Volatile private var kickAfterFrames = -1

    private fun startFake(token: String): Boolean {
        val s = try { ServerSocket(Deckhub.PORT, 4, java.net.InetAddress.getLoopbackAddress()) } catch (e: Exception) { return false }
        server = s
        thread(isDaemon = true) {
            while (!s.isClosed) {
                val c = try { s.accept() } catch (e: Exception) { break }
                thread(isDaemon = true) {
                    val i = BufferedInputStream(c.getInputStream()); val o = c.getOutputStream()
                    fun line(): String? { val sb = StringBuilder(); while (true) { val b = i.read(); if (b < 0) return null; if (b == 10) return sb.toString(); sb.append(b.toChar()) } }
                    if (line() != "HELLO,$token") { o.write("!token\n".toByteArray()); c.close(); return@thread }
                    o.write("OK gauge-display test\n".toByteArray())
                    var frames = 0
                    while (true) {
                        val l = line() ?: break
                        seen.add(l.take(12))
                        when {
                            l == "R" -> break
                            l.startsWith("F") -> {
                                val n = l.substring(1).toInt(); val buf = ByteArray(n); var got = 0
                                while (got < n) { val r = i.read(buf, got, n - got); if (r < 0) break; got += r }
                                frames++
                                if (frames == kickAfterFrames) { o.write("!link: another device took the gauge\n".toByteArray()); c.close(); return@thread }
                                o.write(if (buf[0] == 0xFF.toByte()) ".\n".toByteArray() else "!not a JPEG\n".toByteArray())
                            }
                            l.startsWith("C") -> o.write("reply to ${l.substring(1)}\n".toByteArray())
                        }
                    }
                    c.close()
                }
            }
        }
        return true
    }

    @After fun tearDown() { Deckhub.release(); server?.close() }

    private val jpeg = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 1, 2, 3)

    @Test fun takeOverSendReleaseAndBadToken() {
        if (!startFake("s3cret")) return                      // port busy on this machine: nothing to test against
        val host = listOf("127.0.0.1")
        assertEquals("deckhub did not accept that token", Deckhub.connect(host, "wrong"))
        assertFalse(Deckhub.isOpen)
        assertNull(Deckhub.connect(host, "s3cret")); assertTrue(Deckhub.isOpen)
        Display.route = Display.Route.DECKHUB
        assertTrue(Display.sendFrame(jpeg).ok)
        val bad = Display.sendFrame(byteArrayOf(1, 2, 3))
        assertFalse(bad.ok); assertEquals("not a JPEG", bad.error)
        assertEquals("reply to H", Display.command("H"))
        Deckhub.release(); assertFalse(Deckhub.isOpen)
        Thread.sleep(200)
        assertTrue("the fake saw the release", seen.contains("R"))
        Display.route = Display.Route.USB
    }

    @Test fun anotherDeviceTakingTheGaugeClosesOurLink() {
        if (!startFake("t")) return
        kickAfterFrames = 2
        assertNull(Deckhub.connect(listOf("127.0.0.1"), "t"))
        assertTrue(Deckhub.sendFrame(jpeg).ok)
        val r = Deckhub.sendFrame(jpeg)
        assertFalse(r.ok); assertTrue(r.error, r.error!!.startsWith("link"))
        assertFalse("we let go when someone else took it", Deckhub.isOpen)
    }

    @Test fun missingTokenIsExplained() {
        assertEquals("enter the deck token first", Deckhub.connect(listOf("127.0.0.1"), " "))
    }

    /** The gauge link speaks the same protocol; a second instance on any free port, like the one in the display. */
    @Test fun gaugeLinkInstanceBusyAndMultiLineReplies() {
        val s = ServerSocket(0, 4, java.net.InetAddress.getLoopbackAddress())
        var first = true
        thread(isDaemon = true) {
            while (!s.isClosed) {
                val c = try { s.accept() } catch (e: Exception) { break }
                val i = BufferedInputStream(c.getInputStream()); val o = c.getOutputStream()
                fun line(): String? { val sb = StringBuilder(); while (true) { val b = i.read(); if (b < 0) return null; if (b == 10) return sb.toString(); sb.append(b.toChar()) } }
                line()
                if (first) { first = false; o.write("!busy: a PC is using the link's USB port\n".toByteArray()); c.close(); continue }
                o.write("OK gauge-link 0.3\n".toByteArray())
                // Ck: many lines, joined with " | " by the link - longer than the old 1 KB line limit
                val ck = (1..40).joinToString(" | ") { "k ch$it kPa 0 700 sig Custom channel number $it" } + " | k end"
                while (true) { val l = line() ?: break; if (l == "R") break; if (l == "CCk") o.write("$ck\n".toByteArray()) }
                c.close()
            }
        }
        val link = object : FrameService("the gauge link", s.localPort, listOf("127.0.0.1"), "is the phone on the gauge's WiFi?") {}
        try {
            assertEquals("the gauge link is busy: a PC is using the link's USB port", link.connect(listOf("127.0.0.1"), "t"))
            assertNull(link.connect(listOf("127.0.0.1"), "t"))
            assertEquals("OK gauge-link 0.3", link.greeting)
            val ch = VehicleData.parseChannels(link.command("Ck"))!!
            assertEquals(40, ch.size); assertEquals("ch40", ch.last().key)
            link.release(); assertFalse(link.isOpen)
            s.close(); Thread.sleep(50)
            val err = link.connect(listOf("127.0.0.1"), "t")
            assertTrue(err, err!!.startsWith("could not reach the gauge link") && err.endsWith("is the phone on the gauge's WiFi?"))
        } finally { link.release(); s.close() }
    }
}
