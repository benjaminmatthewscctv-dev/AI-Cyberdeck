package com.cyberdeck.gaugelink

import java.io.ByteArrayOutputStream
import java.security.MessageDigest

/**
 * Flashing the gauge link (the Arduino Nano ESP32 inside the display) from the phone over USB, through the ESP32-S3's own ROM
 * bootloader - the same protocol esptool speaks, so it works even when the sketch on the Nano is broken.
 *
 * Nothing here touches Android: NanoUsb gives it a Port, the tests give it a simulated ROM (EspRomTest). What it does:
 *  - SLIP-framed commands, answered by the ROM with a value and two status bytes (esptool loader.py: command / check_command);
 *  - checks the chip is an ESP32-S3 (GET_SECURITY_INFO chip id 9);
 *  - writes the sketch into the app slot that is NOT running, verifies it by MD5, and only then points the boot record (otadata) at
 *    it - so a cable pulled half-way leaves the old sketch booting, exactly like the link's own WiFi update;
 *  - resets the Nano into the new sketch.
 *
 * The S3 ROM cannot read flash back (READ_FLASH_SLOW is ESP32-only), but it can MD5 any region, so the running slot is found by
 * matching the MD5 of each 32-byte otadata record against every record the bootloader could have written.
 */
class EspRom(private val port: Port, private val log: (String) -> Unit = {}) {

    class RomError(msg: String) : Exception(msg)

    companion object {
        const val SYNC = 0x08; const val WRITE_REG = 0x09; const val READ_REG = 0x0A
        const val FLASH_BEGIN = 0x02; const val FLASH_DATA = 0x03; const val FLASH_END = 0x04
        const val SPI_SET_PARAMS = 0x0B; const val SPI_ATTACH = 0x0D; const val SPI_FLASH_MD5 = 0x13; const val GET_SECURITY_INFO = 0x14

        const val CHIP_ID_S3 = 9
        const val BLOCK = 0x400                        // the ROM's flash write block (esptool FLASH_WRITE_SIZE for ROM loaders)
        const val FLASH_SIZE = 16 * 1024 * 1024        // Nano ESP32: 16 MB
        // The Nano ESP32's partition table (arduino-esp32 nano_nora, read from gauge_link.ino.partitions.bin):
        // nvs 0x9000, otadata 0xE000 (2 x 4 KB), app0 0x10000 and app1 0x310000 (3 MB each), ffat 0x610000, factory 0xF70000.
        const val OTADATA = 0xE000
        const val SECTOR = 0x1000
        val APP_SLOTS = intArrayOf(0x10000, 0x310000)
        const val APP_MAX = 0x300000

        // ESP32-S3 registers used for the reset (esptool targets/esp32s3.py)
        const val RTC_CNTL_OPTION1 = 0x6000812C; const val FORCE_DOWNLOAD_BOOT = 0x1
        const val GPIO_STRAP = 0x60004038; const val STRAP_SPI_BOOT = 1 shl 3
        const val WDT_CONFIG0 = 0x60008098; const val WDT_CONFIG1 = 0x6000809C; const val WDT_PROTECT = 0x600080B0; const val WDT_KEY = 0x50D83AA1
        const val SWD_CONF = 0x600080B4; const val SWD_PROTECT = 0x600080B8; const val SWD_KEY = 0x8F1D312A.toInt(); const val SWD_AUTO_FEED = 1 shl 31

        const val OTA_STATE_UNDEFINED = -1             // 0xFFFFFFFF: what IDF writes without rollback; the bootloader boots it
        private val BOOTABLE_STATES = intArrayOf(-1, 0, 1, 2)   // undefined, new, pending verify, valid (3 invalid / 4 aborted do not boot)

        fun checksum(d: ByteArray, off: Int = 0, len: Int = d.size - off): Int {
            var s = 0xEF
            for (i in off until off + len) s = s xor (d[i].toInt() and 0xFF)
            return s
        }

        fun slip(pkt: ByteArray): ByteArray {
            val o = ByteArrayOutputStream(pkt.size + 16)
            o.write(0xC0)
            for (b in pkt) when (b.toInt() and 0xFF) {
                0xC0 -> { o.write(0xDB); o.write(0xDC) }
                0xDB -> { o.write(0xDB); o.write(0xDD) }
                else -> o.write(b.toInt())
            }
            o.write(0xC0)
            return o.toByteArray()
        }

        fun le32(v: Int) = byteArrayOf(v.toByte(), (v shr 8).toByte(), (v shr 16).toByte(), (v shr 24).toByte())
        fun le32(b: ByteArray, at: Int) = (b[at].toInt() and 0xFF) or ((b[at + 1].toInt() and 0xFF) shl 8) or
            ((b[at + 2].toInt() and 0xFF) shl 16) or ((b[at + 3].toInt() and 0xFF) shl 24)
        fun words(vararg v: Int): ByteArray = v.fold(ByteArray(0)) { acc, x -> acc + le32(x) }

        /** One otadata record as the ESP-IDF bootloader reads it: seq, a 20-byte label left erased, state, CRC of seq. */
        fun otaRecord(seq: Int, state: Int = OTA_STATE_UNDEFINED): ByteArray {
            val r = ByteArray(32) { 0xFF.toByte() }
            le32(seq).copyInto(r, 0)
            le32(state).copyInto(r, 24)
            // esp_rom_crc32_le(UINT32_MAX, &seq, 4): zlib's CRC-32 continued from 0xFFFFFFFF (0x4743989A for seq 1)
            le32(crcFrom(0xFFFFFFFFL, le32(seq)).toInt()).copyInto(r, 28)
            return r
        }
        // zlib crc32(data, start) with a previous value, as Python's binascii.crc32(data, start) and esp_rom_crc32_le do
        internal fun crcFrom(start: Long, data: ByteArray): Long {
            var crc = start.inv() and 0xFFFFFFFFL
            for (b in data) {
                crc = crc xor (b.toLong() and 0xFF)
                repeat(8) { crc = if (crc and 1L != 0L) (crc ushr 1) xor 0xEDB88320L else crc ushr 1 }
            }
            return crc.inv() and 0xFFFFFFFFL
        }

        fun md5hex(b: ByteArray, off: Int = 0, len: Int = b.size - off): String =
            MessageDigest.getInstance("MD5").apply { update(b, off, len) }.digest().joinToString("") { "%02x".format(it) }

        /** What a Nano sketch image must look like before it goes anywhere near the flash. null = fine. */
        fun appImageProblem(img: ByteArray): String? {
            if (img.size < 64 * 1024) return "that file is too small to be the link's firmware (${img.size / 1024} KB)"
            if (img.size > APP_MAX) return "that file is larger than the Nano's 3 MB app slot"
            if (img[0] != 0xE9.toByte()) return "that is not an ESP32 application image (pick gauge_link.ino.bin)"
            if (img.size > 0x8002 && img[0x8000] == 0xAA.toByte() && img[0x8001] == 0x50.toByte())
                return "that is the merged image (bootloader and all) - pick gauge_link.ino.bin, the sketch alone"
            val chip = (img[12].toInt() and 0xFF) or ((img[13].toInt() and 0xFF) shl 8)
            if (chip != CHIP_ID_S3) return "that image is built for another ESP32 (chip id $chip), not the Nano's ESP32-S3"
            return null
        }
    }

    // ---------------------------------------------------------------- framing
    private val rx = ByteArray(4096)
    private var rxLen = 0; private var rxPos = 0

    private fun nextByte(deadline: Long): Int {
        while (rxPos >= rxLen) {
            val left = deadline - System.currentTimeMillis()
            if (left <= 0) return -1
            rxLen = port.read(rx, minOf(left, 200L).toInt()); rxPos = 0
            if (rxLen < 0) rxLen = 0
        }
        return rx[rxPos++].toInt() and 0xFF
    }

    /** One SLIP frame, or null on timeout. */
    private fun readFrame(timeoutMs: Long): ByteArray? {
        val deadline = System.currentTimeMillis() + timeoutMs
        while (true) {                                                   // up to the opening 0xC0
            val b = nextByte(deadline); if (b < 0) return null
            if (b == 0xC0) break
        }
        val o = ByteArrayOutputStream()
        while (true) {
            var b = nextByte(deadline); if (b < 0) return null
            if (b == 0xC0) { if (o.size() == 0) continue else return o.toByteArray() }   // back-to-back delimiters: keep going
            if (b == 0xDB) { b = nextByte(deadline); if (b < 0) return null; b = if (b == 0xDC) 0xC0 else if (b == 0xDD) 0xDB else b }
            o.write(b)
        }
    }

    private fun flushInput() { rxLen = 0; rxPos = 0; while (port.read(rx, 20) > 0) { } }

    /** Sends one command and returns (value, data) of the matching response. */
    fun command(op: Int, data: ByteArray, chk: Int = 0, timeoutMs: Long = 3000): Pair<Int, ByteArray> {
        val pkt = byteArrayOf(0, op.toByte(), data.size.toByte(), (data.size shr 8).toByte()) + le32(chk) + data
        if (!port.write(slip(pkt))) throw RomError("the Nano stopped taking data over USB")
        val deadline = System.currentTimeMillis() + timeoutMs
        while (true) {
            val left = deadline - System.currentTimeMillis()
            val p = readFrame(maxOf(left, 1)) ?: throw RomError("no answer from the Nano's bootloader (command 0x%02X)".format(op))
            if (p.size < 8 || p[0].toInt() != 1) continue
            if ((p[1].toInt() and 0xFF) != op) continue                   // leftover answers (the ROM answers SYNC eight times)
            return le32(p, 4) to p.copyOfRange(8, p.size)
        }
    }

    /** A command whose last two status bytes (after `respLen` bytes of result) must say success. Returns the result bytes. */
    private fun check(what: String, op: Int, data: ByteArray, chk: Int = 0, respLen: Int = 0, timeoutMs: Long = 3000): Pair<Int, ByteArray> {
        val (v, d) = command(op, data, chk, timeoutMs)
        if (d.size < respLen + 2) {
            if (d.isNotEmpty() && d[0].toInt() != 0) throw RomError("$what failed (error 0x%02X)".format(d.getOrElse(1) { 0 }.toInt() and 0xFF))
            throw RomError("$what: short answer from the bootloader")
        }
        if (d[respLen].toInt() != 0) throw RomError("$what failed (error 0x%02X)".format(d[respLen + 1].toInt() and 0xFF))
        return v to d.copyOfRange(0, respLen)
    }

    private fun perMb(msPerMb: Long, size: Int) = maxOf(3000L, msPerMb * size / 1_000_000L)

    // ---------------------------------------------------------------- commands
    fun sync(): Boolean {
        val body = byteArrayOf(0x07, 0x07, 0x12, 0x20) + ByteArray(32) { 0x55 }
        repeat(8) {
            flushInput()
            try { command(SYNC, body, timeoutMs = 300); Thread.sleep(50); flushInput(); return true } catch (_: RomError) { }
        }
        return false
    }

    fun readReg(addr: Int): Int = check("read register", READ_REG, le32(addr)).first
    fun writeReg(addr: Int, value: Int, mask: Int = -1) { check("write register", WRITE_REG, words(addr, value, mask, 0)) }

    /** The chip id from GET_SECURITY_INFO (ESP32-S3 and later), or null if the ROM does not say. */
    fun chipId(): Int? = try { le32(check("security info", GET_SECURITY_INFO, ByteArray(0), respLen = 20).second, 12) } catch (_: RomError) { null }

    fun attach() {
        check("configure the flash pins", SPI_ATTACH, ByteArray(8))
        check("set flash parameters", SPI_SET_PARAMS, words(0, FLASH_SIZE, 64 * 1024, 4 * 1024, 256, 0xFFFF))
    }

    /** USB-Serial/JTAG (manual recovery mode): the RTC and super watchdogs keep running in the ROM and would reset it mid-flash. */
    fun disableWatchdogs() {
        writeReg(WDT_PROTECT, WDT_KEY); writeReg(WDT_CONFIG0, 0); writeReg(WDT_PROTECT, 0)
        writeReg(SWD_PROTECT, SWD_KEY); writeReg(SWD_CONF, readReg(SWD_CONF) or SWD_AUTO_FEED); writeReg(SWD_PROTECT, 0)
    }

    fun md5(addr: Int, size: Int): String =
        String(check("check the flash", SPI_FLASH_MD5, words(addr, size, 0, 0), respLen = 32, timeoutMs = perMb(8000, size)).second, Charsets.US_ASCII).lowercase()

    /** Erases and writes `data` at `addr` in ROM-sized blocks (the last one padded with 0xFF), three tries per block like esptool. */
    fun writeFlash(addr: Int, data: ByteArray, progress: (Int, Int) -> Unit = { _, _ -> }) {
        val blocks = (data.size + BLOCK - 1) / BLOCK
        check("erase the flash", FLASH_BEGIN, words(data.size, blocks, BLOCK, addr, 0), timeoutMs = perMb(30_000, data.size))
        for (seq in 0 until blocks) {
            val blk = ByteArray(BLOCK) { 0xFF.toByte() }
            val n = minOf(BLOCK, data.size - seq * BLOCK)
            data.copyInto(blk, 0, seq * BLOCK, seq * BLOCK + n)
            var tries = 3
            while (true) {
                try { check("write the flash", FLASH_DATA, words(BLOCK, seq, 0, 0) + blk, checksum(blk), timeoutMs = 3000); break }
                catch (e: RomError) { if (--tries == 0) throw RomError("${e.message} at block $seq of $blocks") }
            }
            progress(minOf((seq + 1) * BLOCK, data.size), data.size)
        }
    }

    // ---------------------------------------------------------------- which app slot runs now
    data class Boot(val sector: Int, val seq: Int)          // the otadata sector holding the record the bootloader follows, and its seq

    private val recordIndex: Map<String, Int> by lazy {       // MD5 of every record the bootloader could boot -> its seq
        val m = HashMap<String, Int>()
        for (seq in 1..20000) for (st in BOOTABLE_STATES) m[md5hex(otaRecord(seq, st))] = seq
        m
    }

    /** The record the bootloader follows now (highest valid seq), or null when neither sector holds one (it boots factory or app0). */
    fun currentBoot(): Boot? {
        var best: Boot? = null
        for (s in 0..1) {
            val seq = recordIndex[md5(OTADATA + s * SECTOR, 32)] ?: continue
            if (best == null || seq > best.seq) best = Boot(s, seq)
        }
        return best
    }

    // ---------------------------------------------------------------- reset
    /** Leaves the ROM and starts the sketch. false = the Nano could not be reset from here (the user presses reset / replugs). */
    fun reset(usbJtag: Boolean, setLines: ((dtr: Boolean, rts: Boolean) -> Unit)?): Boolean {
        runCatching { writeReg(RTC_CNTL_OPTION1, 0, FORCE_DOWNLOAD_BOOT) }   // or the ROM comes straight back (arduino-esp32 #6762)
        if (usbJtag && setLines != null) {                                    // USB-Serial/JTAG resets on RTS, like a serial adapter
            setLines(false, true); Thread.sleep(200); setLines(false, false); return true
        }
        val strap = runCatching { readReg(GPIO_STRAP) }.getOrNull() ?: return false
        if (strap and STRAP_SPI_BOOT == 0) return false                       // GPIO0 held low (B1 bridged): it would boot the ROM again
        return runCatching {
            writeReg(WDT_PROTECT, WDT_KEY); writeReg(WDT_CONFIG1, 2000)
            writeReg(WDT_CONFIG0, (1 shl 31) or (5 shl 28) or (1 shl 8) or 2)
            runCatching { writeReg(WDT_PROTECT, 0) }                          // the chip may already be resetting
            true
        }.getOrDefault(false)
    }

    // ---------------------------------------------------------------- the whole job
    data class Result(val slot: Int, val seq: Int, val md5: String, val resetOk: Boolean)

    /**
     * Writes a gauge_link.ino.bin into the idle app slot, verifies it, then points the boot record at it and resets the Nano.
     * `status` gets one line per step for the screen; `progress` the bytes written.
     */
    fun flashSketch(img: ByteArray, usbJtag: Boolean, setLines: ((Boolean, Boolean) -> Unit)?,
                    status: (String) -> Unit, progress: (Int, Int) -> Unit): Result {
        appImageProblem(img)?.let { throw RomError(it) }
        status("Talking to the Nano's bootloader…")
        if (!sync()) throw RomError("the Nano's bootloader did not answer - unplug it, then try again")
        val chip = chipId()
        if (chip != null && chip != CHIP_ID_S3) throw RomError("that is not an ESP32-S3 (chip id $chip) - is it the Nano ESP32?")
        if (usbJtag) runCatching { disableWatchdogs() }.onFailure { log("could not stop the watchdogs: ${it.message}") }
        attach()

        status("Finding which firmware slot runs now…")
        val boot = currentBoot()
        val running = boot?.let { (it.seq - 1) % 2 }                          // ota_seq 1, 3, 5.. = app0; 2, 4, 6.. = app1
        val slot = if (running == 0) 1 else 0                                  // nothing valid: the bootloader runs factory; use app0
        var seq = (boot?.seq ?: 0) + 1; if ((seq - 1) % 2 != slot) seq++
        val recSector = if (boot == null) 0 else 1 - boot.sector               // keep the old record until the new one is written
        log("otadata: ${boot ?: "none"} -> write app$slot at 0x%X, seq $seq in sector $recSector".format(APP_SLOTS[slot]))

        status("Writing the new firmware into slot app$slot (the running one is left alone)…")
        writeFlash(APP_SLOTS[slot], img, progress)
        status("Checking what was written…")
        val want = md5hex(img); val got = md5(APP_SLOTS[slot], img.size)
        if (want != got) throw RomError("the written firmware does not match (MD5 $got, expected $want) - nothing was switched; try again")

        status("Switching the Nano over to the new firmware…")
        val sector = ByteArray(SECTOR) { 0xFF.toByte() }; otaRecord(seq).copyInto(sector, 0)
        writeFlash(OTADATA + recSector * SECTOR, sector)
        if (md5(OTADATA + recSector * SECTOR, SECTOR) != md5hex(sector)) throw RomError("the boot record did not verify - the old firmware still boots; try again")

        status("Restarting the Nano…")
        val ok = reset(usbJtag, setLines)
        return Result(slot, seq, got, ok)
    }
}
