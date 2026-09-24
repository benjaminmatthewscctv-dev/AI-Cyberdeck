package com.cyberdeck.gaugelink

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.zip.CRC32

/**
 * The firmware update, run against a simulated display. The simulation follows fw/src/main.c and iap.c: it parses ESC _ ... ESC \
 * commands, answers `w<len> <crc>` with "fw: send", collects exactly <len> bytes, and applies iap_check's rules to decide between
 * "programming" and "REJECTED". The failure modes are the ones a phone actually meets: a cable pulled mid-transfer, a byte damaged on
 * the way, firmware too old to update itself, and a display that restarts before it gets its answer out.
 */
class FlasherTest {

    /** A firmware-shaped image: valid stack pointer and reset vector, then filler. */
    private fun image(size: Int = 200_000, seed: Int = 7): ByteArray {
        val b = ByteArray(size) { ((it * 31 + seed) and 0xff).toByte() }
        fun put(o: Int, v: Long) { for (i in 0..3) b[o + i] = ((v shr (8 * i)) and 0xff).toByte() }
        put(0, 0x20080000L)          // initial SP: top of RAM, as the real image has
        put(4, 0x080002A5L)          // reset handler, thumb bit set
        return b
    }

    private class FakeDisplay(
        val oldFirmware: Boolean = false,
        val stallAfter: Int = -1,         // stop accepting data after this many image bytes (cable pulled)
        val corruptAt: Int = -1,          // flip one image byte on arrival
        val silentAfterImage: Boolean = false,
    ) : Port {
        private val out = ArrayDeque<Byte>()
        private val cmd = ByteArrayOutputStream()
        private var inApc = false; private var sawEsc = false
        private var pending = 0; private var expectCrc = 0L
        val received = ByteArrayOutputStream()
        var imageBytes = 0; private set

        private fun say(s: String) = s.toByteArray(Charsets.ISO_8859_1).forEach { out.addLast(it) }

        private fun handle(c: String) {
            when {
                c.startsWith("w") && !oldFirmware -> {
                    val parts = c.substring(1).trim().split(' ')
                    val len = parts[0].toIntOrNull() ?: 0
                    if (len !in 1..1024 * 1024) { say("fw: w<len> <crc32hex>\r\n"); return }
                    pending = len; expectCrc = parts.getOrNull(1)?.toLong(16) ?: 0
                    say("fw: send $len bytes\r\n")
                }
                c == "H" && !oldFirmware -> say("hello DiaGauge-FX fw=1.0 code=10 proto=1 max=1048576 panel=800x480 built=Sep 22 2026 12:00:00\r\n")
                else -> say("apc '$c' ignored (? for help)\r\n")
            }
        }

        private fun finish() {
            val img = received.toByteArray()
            val crc = CRC32().apply { update(img) }.value
            fun le32(o: Int) = (img[o].toLong() and 0xff) or ((img[o + 1].toLong() and 0xff) shl 8) or
                               ((img[o + 2].toLong() and 0xff) shl 16) or ((img[o + 3].toLong() and 0xff) shl 24)
            val sp = le32(0); val rv = le32(4)
            if (silentAfterImage) return
            when {
                crc != expectCrc -> say("fw: CRC mismatch: got %08X, expected %08X - REJECTED, nothing changed\r\n".format(crc, expectCrc))
                sp < 0x20000000L || sp > 0x20080000L || rv < 0x08000000L || rv >= 0x08040000L || rv and 1L == 0L ->
                    say("fw: not a firmware image - REJECTED, nothing changed\r\n")
                else -> say("fw: image ok: ${img.size} bytes, CRC %08X - programming, back in a few seconds\r\n".format(crc))
            }
        }

        override fun write(data: ByteArray, off: Int, len: Int): Boolean {
            for (i in off until off + len) {
                var b = data[i]
                if (pending > 0) {
                    if (stallAfter >= 0 && imageBytes >= stallAfter) return false
                    if (imageBytes == corruptAt) b = (b.toInt() xor 0x40).toByte()
                    received.write(b.toInt()); imageBytes++
                    if (--pending == 0) finish()
                    continue
                }
                val v = b.toInt() and 0xff
                when {
                    !inApc && v == 0x1b -> sawEsc = true
                    !inApc && sawEsc && v == '_'.code -> { inApc = true; sawEsc = false; cmd.reset() }
                    inApc && v == 0x1b -> sawEsc = true
                    inApc && sawEsc && v == '\\'.code -> { inApc = false; sawEsc = false; handle(cmd.toString(Charsets.ISO_8859_1.name())) }
                    inApc -> cmd.write(v)
                    else -> sawEsc = false
                }
            }
            return true
        }

        override fun read(buf: ByteArray, timeoutMs: Int): Int {
            var n = 0
            while (n < buf.size && out.isNotEmpty()) buf[n++] = out.removeFirst()
            if (n == 0) Thread.sleep(minOf(timeoutMs, 5).toLong())
            return n
        }
    }

    @Test fun updatesWhenEverythingWorks() {
        val img = image()
        val d = FakeDisplay()
        var last = 0
        val r = Flasher(d).flash(img) { sent, total -> assertEquals(img.size, total); assertTrue(sent >= last); last = sent }
        assertEquals(r.message, Flasher.Stage.PROGRAMMING, r.stage)
        assertEquals(img.size, last)
        assertTrue("the display got exactly the image", d.received.toByteArray().contentEquals(img))
    }

    @Test fun byteDamagedOnTheWayIsRejectedByTheDisplay() {
        val r = Flasher(FakeDisplay(corruptAt = 12_345)).flash(image())
        assertEquals(Flasher.Stage.REJECTED, r.stage)
        assertTrue(r.message, r.message.contains("CRC mismatch"))
    }

    @Test fun cablePulledMidTransferChangesNothing() {
        val r = Flasher(FakeDisplay(stallAfter = 50_000)).flash(image())
        assertEquals(Flasher.Stage.FAILED, r.stage)
        assertFalse("programming cannot have started", r.mayHaveStarted)
        assertTrue(r.message, r.message.contains("keeps its old firmware"))
    }

    @Test fun firmwareTooOldToUpdateItselfIsExplained() {
        val r = Flasher(FakeDisplay(oldFirmware = true)).flash(image())
        assertEquals(Flasher.Stage.REJECTED, r.stage)
        assertTrue(r.message, r.message.contains("J1"))
    }

    @Test fun lostReplyAfterTheImageIsFlaggedAsPossiblyStarted() {
        val r = Flasher(FakeDisplay(silentAfterImage = true)).flash(image())
        assertEquals(Flasher.Stage.FAILED, r.stage)
        assertTrue("the app must check the version when the display returns", r.mayHaveStarted)
    }

    @Test fun wrongFileNeverReachesTheDisplay() {
        val d = FakeDisplay()
        val notFirmware = ByteArray(100_000) { 0x41 }                   // e.g. a text file picked by mistake
        val r = Flasher(d).flash(notFirmware)
        assertEquals(Flasher.Stage.REJECTED, r.stage)
        assertEquals("nothing was sent", 0, d.imageBytes)
        assertNotNull(FirmwareImage.problem(ByteArray(10)))
        assertNotNull(FirmwareImage.problem(image(2 * 1024 * 1024)))
    }

    @Test fun identityIsReadAndOldFirmwareIsRecognised() {
        val id = Identity.parse("hello DiaGauge-FX fw=1.0 code=10 proto=1 max=1048576 panel=800x480 built=Sep 22 2026 12:00:00\r\n")
        assertNotNull(id); id!!
        assertEquals("1.0", id.version); assertEquals(10, id.code); assertEquals(1048576, id.maxLen)
        assertEquals("Sep 22 2026 12:00:00", id.built)
        assertNull(Identity.parse("apc 'H' ignored (? for help)"))
        assertNull(Identity.parse(null))
    }

    @Test fun notificationLinesAreSafeForTheDisplay() {
        assertEquals("Messages: Sam - see you at 6", NotifyForwarder.text("Messages", "Sam", "see you at 6"))
        assertEquals("Mail: Invoice", NotifyForwarder.text("Mail", "Invoice", ""))
        assertNull(NotifyForwarder.text("Clock", "", ""))
        val nasty = NotifyForwarder.text("X", "a\u001b\\b\u00e9\ud83d\ude00", "line1\nline2")!!
        assertTrue(nasty, nasty.all { it in ' '..'~' } && !nasty.contains('\u001b'))
        assertTrue(NotifyForwarder.text("App", "t".repeat(200), "")!!.length <= 60)
    }

    /** The real build output must pass the app's checks - otherwise the phone would refuse genuine firmware. */
    @Test fun theRealFirmwareBuildPassesTheAppsChecks() {
        val bin = listOf("../../fw/.pio/build/diagauge/firmware.bin", "../fw/.pio/build/diagauge/firmware.bin").map(::File).firstOrNull { it.exists() }
            ?: return                                                     // no firmware build on this machine: nothing to compare
        val bytes = bin.readBytes()
        assertNull("real firmware ${bin.path} rejected: ${FirmwareImage.problem(bytes)}", FirmwareImage.problem(bytes))
        assertEquals(Flasher.Stage.PROGRAMMING, Flasher(FakeDisplay()).flash(bytes).stage)
    }
}
