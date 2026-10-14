package com.cyberdeck.gaugelink

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.security.MessageDigest
import java.util.ArrayDeque

/**
 * Flashing the Nano ESP32 through its ROM bootloader, against a simulated ESP32-S3 ROM that follows esptool's view of it: SLIP
 * frames, `<BBHI` headers, two status bytes after any result, SYNC answered eight times, FLASH_BEGIN erasing whole sectors,
 * FLASH_DATA checked against the 0xEF-seeded XOR checksum, MD5 as 32 lowercase hex characters.
 */
class EspRomTest {

    private class FakeRom(val chipId: Int = 9, val strapGpio0High: Boolean = true) : Port {
        val flash = ByteArray(16 * 1024 * 1024) { 0xFF.toByte() }
        val regWrites = mutableListOf<Pair<Int, Int>>()
        var failBlockOnce = -1                       // answer this FLASH_DATA seq with a checksum error the first time
        var corruptWrites = false                    // store garbage: the MD5 check must catch it
        var cmds = mutableListOf<Int>()
        private val out = ArrayDeque<Byte>()
        private val inFrame = ByteArrayOutputStream(); private var inEsc = false; private var inside = false
        private var beginAddr = 0; private var beginBlocks = 0; private var blockSize = 0

        override fun write(data: ByteArray, off: Int, len: Int): Boolean {
            for (i in off until off + len) {
                val b = data[i].toInt() and 0xFF
                if (b == 0xC0) { if (inside && inFrame.size() > 0) handle(inFrame.toByteArray()); inFrame.reset(); inside = true; continue }
                if (!inside) continue
                if (inEsc) { inFrame.write(if (b == 0xDC) 0xC0 else 0xDB); inEsc = false } else if (b == 0xDB) inEsc = true else inFrame.write(b)
            }
            return true
        }
        override fun read(buf: ByteArray, timeoutMs: Int): Int {
            var n = 0
            while (n < buf.size && out.isNotEmpty()) buf[n++] = out.poll()!!
            return n
        }
        private fun reply(op: Int, value: Int = 0, result: ByteArray = ByteArray(0), status: Int = 0, err: Int = 0) {
            val d = result + byteArrayOf(status.toByte(), err.toByte(), 0, 0)      // ROM loaders send 4 status bytes; esptool reads 2
            val pkt = byteArrayOf(1, op.toByte(), d.size.toByte(), (d.size shr 8).toByte()) + EspRom.le32(value) + d
            for (b in EspRom.slip(pkt)) out.add(b)
        }
        private fun handle(p: ByteArray) {
            val op = p[1].toInt() and 0xFF; val len = (p[2].toInt() and 0xFF) or ((p[3].toInt() and 0xFF) shl 8)
            val chk = EspRom.le32(p, 4); val d = p.copyOfRange(8, 8 + len)
            cmds.add(op)
            when (op) {
                EspRom.SYNC -> repeat(8) { reply(op, 0x12345678) }
                EspRom.GET_SECURITY_INFO -> reply(op, 0, ByteArray(12) + EspRom.le32(chipId) + EspRom.le32(0))
                EspRom.SPI_ATTACH, EspRom.SPI_SET_PARAMS -> reply(op)
                EspRom.READ_REG -> reply(op, when (EspRom.le32(d, 0)) { EspRom.GPIO_STRAP -> if (strapGpio0High) 1 shl 3 else 0; else -> 0 })
                EspRom.WRITE_REG -> { regWrites.add(EspRom.le32(d, 0) to EspRom.le32(d, 4)); reply(op) }
                EspRom.FLASH_BEGIN -> {
                    val size = EspRom.le32(d, 0); beginBlocks = EspRom.le32(d, 4); blockSize = EspRom.le32(d, 8); beginAddr = EspRom.le32(d, 12)
                    assertEquals("S3 ROM takes the 5-word FLASH_BEGIN", 20, d.size)
                    val start = beginAddr and 0xFFF.inv(); val end = (beginAddr + size + 0xFFF) and 0xFFF.inv()
                    for (i in start until end) flash[i] = 0xFF.toByte()
                    reply(op)
                }
                EspRom.FLASH_DATA -> {
                    val n = EspRom.le32(d, 0); val seq = EspRom.le32(d, 4); val blk = d.copyOfRange(16, 16 + n)
                    if (seq == failBlockOnce) { failBlockOnce = -1; reply(op, status = 1, err = 7); return }
                    if (chk != EspRom.checksum(blk)) { reply(op, status = 1, err = 7); return }
                    assertTrue(seq < beginBlocks); assertEquals(blockSize, n)
                    blk.copyInto(flash, beginAddr + seq * n)
                    if (corruptWrites) flash[beginAddr + seq * n] = (flash[beginAddr + seq * n] + 1).toByte()
                    reply(op)
                }
                EspRom.SPI_FLASH_MD5 -> {
                    val a = EspRom.le32(d, 0); val n = EspRom.le32(d, 4)
                    reply(op, 0, EspRom.md5hex(flash, a, n).toByteArray(Charsets.US_ASCII))
                }
                else -> reply(op, status = 1, err = 5)
            }
        }
        fun putRecord(sector: Int, seq: Int, state: Int = -1) = EspRom.otaRecord(seq, state).copyInto(flash, EspRom.OTADATA + sector * 0x1000)
    }

    private fun sketch(size: Int = 300_000): ByteArray {
        val b = ByteArray(size) { ((it * 7 + 3) and 0xFF).toByte() }
        b[0] = 0xE9.toByte(); b[12] = 9; b[13] = 0                                  // ESP image magic, chip id ESP32-S3
        b[100] = 0xC0.toByte(); b[101] = 0xDB.toByte()                              // bytes that need SLIP escaping
        return b
    }

    private fun flash(rom: FakeRom, img: ByteArray, jtag: Boolean = false): EspRom.Result =
        EspRom(rom).flashSketch(img, jtag, null, status = {}, progress = { _, _ -> })

    @Test fun otadataRecordMatchesTheBootloader() {
        val r = EspRom.otaRecord(1)
        assertArrayEquals(byteArrayOf(1, 0, 0, 0), r.copyOfRange(0, 4))
        assertTrue(r.copyOfRange(4, 28).all { it == 0xFF.toByte() })
        assertEquals(0x4743989A.toInt(), EspRom.le32(r, 28))                        // esp_rom_crc32_le(UINT32_MAX, seq=1)
    }

    @Test fun freshNanoGetsApp0AndSeq1() {
        val rom = FakeRom(); val img = sketch()
        val res = flash(rom, img)
        assertEquals(0, res.slot); assertEquals(1, res.seq); assertTrue(res.resetOk)
        assertArrayEquals(img, rom.flash.copyOfRange(0x10000, 0x10000 + img.size))
        assertArrayEquals(EspRom.otaRecord(1), rom.flash.copyOfRange(0xE000, 0xE020))
        assertTrue(rom.flash.copyOfRange(0xF000, 0x10000).all { it == 0xFF.toByte() })
        // reset: force-download cleared, then the RTC watchdog armed
        assertEquals(EspRom.RTC_CNTL_OPTION1 to 0, rom.regWrites.first())
        assertTrue(rom.regWrites.any { it.first == EspRom.WDT_PROTECT && it.second == EspRom.WDT_KEY })
        assertTrue(rom.regWrites.any { it.first == EspRom.WDT_CONFIG0 && it.second == ((1 shl 31) or (5 shl 28) or (1 shl 8) or 2) })
    }

    @Test fun runningApp0IsLeftAloneAndApp1Takes() {
        val rom = FakeRom(); rom.putRecord(0, 1)
        val before = rom.flash.copyOfRange(0x10000, 0x20000)
        val img = sketch(); val res = flash(rom, img)
        assertEquals(1, res.slot); assertEquals(2, res.seq)
        assertArrayEquals(img, rom.flash.copyOfRange(0x310000, 0x310000 + img.size))
        assertArrayEquals(before, rom.flash.copyOfRange(0x10000, 0x20000))
        assertArrayEquals("old record kept", EspRom.otaRecord(1), rom.flash.copyOfRange(0xE000, 0xE020))
        assertArrayEquals("new record in the other sector", EspRom.otaRecord(2), rom.flash.copyOfRange(0xF000, 0xF020))
    }

    @Test fun afterWifiUpdatesTheNewestRecordWins() {
        val rom = FakeRom(); rom.putRecord(0, 5, state = 2); rom.putRecord(1, 6)       // app1 running (seq 6), set by OTA
        val res = flash(rom, sketch())
        assertEquals(0, res.slot); assertEquals(7, res.seq)
        assertArrayEquals(EspRom.otaRecord(7), rom.flash.copyOfRange(0xE000, 0xE020))
        assertArrayEquals(EspRom.otaRecord(6), rom.flash.copyOfRange(0xF000, 0xF020))
    }

    @Test fun aRejectedBlockIsSentAgain() {
        val rom = FakeRom(); rom.failBlockOnce = 3
        val img = sketch(); flash(rom, img)
        assertArrayEquals(img, rom.flash.copyOfRange(0x10000, 0x10000 + img.size))
    }

    @Test fun aBadWriteNeverSwitchesTheBootRecord() {
        val rom = FakeRom(); rom.putRecord(0, 1); rom.corruptWrites = true
        try { flash(rom, sketch()); fail("should have failed") } catch (e: EspRom.RomError) { assertTrue(e.message!!, e.message!!.contains("does not match")) }
        assertArrayEquals(EspRom.otaRecord(1), rom.flash.copyOfRange(0xE000, 0xE020))
        assertTrue(rom.flash.copyOfRange(0xF000, 0xF020).all { it == 0xFF.toByte() })
        assertFalse(rom.regWrites.any { it.first == EspRom.WDT_CONFIG0 })
    }

    @Test fun anotherChipIsRefused() {
        val rom = FakeRom(chipId = 5)
        try { flash(rom, sketch()); fail() } catch (e: EspRom.RomError) { assertTrue(e.message!!.contains("not an ESP32-S3")) }
        assertFalse(rom.cmds.contains(EspRom.FLASH_BEGIN))
    }

    @Test fun gpio0HeldLowMeansNoWatchdogReset() {
        val rom = FakeRom(strapGpio0High = false)
        val res = flash(rom, sketch())
        assertFalse(res.resetOk)
        assertFalse(rom.regWrites.any { it.first == EspRom.WDT_CONFIG0 && it.second != 0 })
    }

    @Test fun usbJtagStopsTheWatchdogsAndResetsOnRts() {
        val rom = FakeRom(); val lines = mutableListOf<Pair<Boolean, Boolean>>()
        val res = EspRom(rom).flashSketch(sketch(), true, { d, r -> lines.add(d to r) }, {}, { _, _ -> })
        assertTrue(res.resetOk)
        assertEquals(EspRom.WDT_CONFIG0 to 0, rom.regWrites[1])                     // watchdog off before any flash write
        assertEquals(listOf(false to true, false to false), lines)
    }

    @Test fun imageChecks() {
        assertNull(EspRom.appImageProblem(sketch()))
        assertNotNull(EspRom.appImageProblem(sketch(1000)))
        assertNotNull(EspRom.appImageProblem(sketch().also { it[0] = 0 }))
        assertNotNull(EspRom.appImageProblem(sketch().also { it[12] = 2 }))          // an ESP32-S2 build
        assertNotNull(EspRom.appImageProblem(sketch(0x9000).also { it[0x8000] = 0xAA.toByte(); it[0x8001] = 0x50 }.let { it + ByteArray(70_000) }))
        assertNotNull(EspRom.appImageProblem(ByteArray(0x300001).also { it[0] = 0xE9.toByte(); it[12] = 9 }))
    }

    @Test fun slipEscapesBothSpecialBytes() {
        assertArrayEquals(byteArrayOf(0xC0.toByte(), 1, 0xDB.toByte(), 0xDC.toByte(), 0xDB.toByte(), 0xDD.toByte(), 2, 0xC0.toByte()),
                          EspRom.slip(byteArrayOf(1, 0xC0.toByte(), 0xDB.toByte(), 2)))
        assertEquals(MessageDigest.getInstance("MD5").digest(byteArrayOf(1)).joinToString("") { "%02x".format(it) }, EspRom.md5hex(byteArrayOf(1)))
    }
}
