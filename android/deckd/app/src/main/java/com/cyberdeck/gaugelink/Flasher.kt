package com.cyberdeck.gaugelink

import java.util.zip.CRC32

/**
 * Updating the display's firmware from the phone.
 *
 * The display updates itself: it takes the new image into its RAM, checks its length, CRC-32 and vector table, and only then erases
 * and rewrites its flash from a routine that the update never touches. So a cable pulled or a phone that dies *while the image is
 * being sent* changes nothing - the display times out and keeps its old firmware. The one risky moment is the ten seconds or so of
 * writing after the display has said "programming"; losing power then leaves it needing the J1 bootloader cable.
 *
 * The protocol is the one tools/deck.py and deckd use:
 *   ESC _ w<len> <crc32 hex> ESC \   ->  "fw: send <len> bytes"
 *   <len> raw bytes                  ->  "fw: image ok ... - programming, back in a few seconds"  (then it restarts)
 *                                        "fw: ... - REJECTED, nothing changed" / "fw: transfer timed out, nothing changed"
 *
 * Nothing in this file touches Android, so the whole exchange is tested on a PC against a simulated display (FlasherTest).
 */

/** The link as the flasher needs it: raw bytes out, raw bytes in. GaugeLink provides it over USB; the tests provide a fake display. */
interface Port {
    /** Writes all of it; false when the display stopped taking data. */
    fun write(data: ByteArray, off: Int = 0, len: Int = data.size - off): Boolean
    /** Up to buf.size bytes, waiting at most timeoutMs; 0 when nothing came. */
    fun read(buf: ByteArray, timeoutMs: Int): Int
}

/** What the display reports about itself in answer to `H` (firmware 1.0 and later). Older firmware does not know the command. */
data class Identity(val version: String, val code: Int, val maxLen: Int, val built: String) {
    companion object {
        const val DEFAULT_MAX = 1024 * 1024

        /** e.g. "hello DiaGauge-FX fw=1.0 code=10 proto=1 max=1048576 panel=800x480 built=Sep 22 2026 12:00:00". null if not that. */
        fun parse(reply: String?): Identity? {
            val line = reply?.lineSequence()?.map { it.trim() }?.firstOrNull { it.startsWith("hello DiaGauge-FX") } ?: return null
            val at = line.indexOf(" built=")
            val head = if (at >= 0) line.substring(0, at) else line
            val built = if (at >= 0) line.substring(at + 7).trim() else ""
            val kv = head.split(' ').mapNotNull { f -> f.split('=', limit = 2).takeIf { it.size == 2 }?.let { it[0] to it[1] } }.toMap()
            val code = kv["code"]?.toIntOrNull() ?: return null
            return Identity(kv["fw"] ?: "?", code, kv["max"]?.toIntOrNull() ?: DEFAULT_MAX, built)
        }
    }
}

object FirmwareImage {
    const val APP_MAX = 256 * 1024

    fun crc32(b: ByteArray): Long = CRC32().apply { update(b) }.value

    /**
     * The same checks the display's iap_check makes, run before anything is sent so a wrong file never reaches it. null = fine.
     * Kept identical on purpose: a file this accepts is a file the display accepts.
     */
    fun problem(img: ByteArray, maxLen: Int = Identity.DEFAULT_MAX): String? {
        if (img.size < 1024) return "that file is too small to be display firmware (${img.size} bytes)"
        if (img.size > maxLen) return "that file is larger than the display accepts (${img.size / 1024} KB, limit ${maxLen / 1024} KB)"
        fun le32(o: Int) = (img[o].toLong() and 0xff) or ((img[o + 1].toLong() and 0xff) shl 8) or
                           ((img[o + 2].toLong() and 0xff) shl 16) or ((img[o + 3].toLong() and 0xff) shl 24)
        val sp = le32(0); val reset = le32(4)
        // the reset handler must be in the part the display rewrites (sectors 0-4, 256 KB); beyond that is its own updater
        if (sp < 0x20000000L || sp > 0x20080000L || reset < 0x08000000L || reset >= 0x08000000L + APP_MAX || reset and 1L == 0L)
            return "that is not firmware for this display (stack 0x%08X, reset 0x%08X)".format(sp, reset)
        return null
    }
}

class Flasher(private val port: Port, private val log: (String) -> Unit = {}) {

    enum class Stage { SENDING, PROGRAMMING, REJECTED, FAILED }

    /**
     * PROGRAMMING - the display accepted the image and is rewriting itself; it restarts on its own. Confirm with `H` afterwards.
     * REJECTED    - the display refused it (its own checks); nothing changed.
     * FAILED      - the exchange broke off; nothing changed unless `mayHaveStarted` (the reply was lost around the programming step).
     */
    data class Result(val stage: Stage, val message: String, val reply: String = "", val mayHaveStarted: Boolean = false)

    private val rx = ByteArray(512)

    private fun apc(cmd: String): ByteArray =
        byteArrayOf(0x1b, '_'.code.toByte()) + cmd.toByteArray(Charsets.ISO_8859_1) + byteArrayOf(0x1b, '\\'.code.toByte())

    private fun drain() { repeat(50) { if (port.read(rx, 20) <= 0) return } }

    /** Reads until one of `words` appears (case-sensitive) or `timeoutMs` passes. Returns everything read. */
    private fun readUntil(timeoutMs: Long, vararg words: String): String {
        val sb = StringBuilder()
        val t0 = System.currentTimeMillis()
        while (System.currentTimeMillis() - t0 < timeoutMs) {
            val n = port.read(rx, 100)
            if (n > 0) {
                sb.append(String(rx, 0, n, Charsets.ISO_8859_1))
                if (words.any { sb.contains(it) }) {
                    // let the rest of that line arrive, so the message shown to the user is complete
                    val t1 = System.currentTimeMillis()
                    while (!sb.endsWith("\n") && System.currentTimeMillis() - t1 < 400) { val m = port.read(rx, 50); if (m > 0) sb.append(String(rx, 0, m, Charsets.ISO_8859_1)) }
                    break
                }
            }
        }
        return sb.toString()
    }

    private fun fwLine(text: String, key: String) =
        text.lineSequence().map { it.trim() }.lastOrNull { it.startsWith("fw:") && it.contains(key) }?.removePrefix("fw:")?.trim() ?: text.trim()

    /** Sends one image. `progress(sent, total)` is called as the bytes go out. Blocking: run it off the main thread. */
    fun flash(img: ByteArray, progress: (Int, Int) -> Unit = { _, _ -> }): Result {
        FirmwareImage.problem(img)?.let { return Result(Stage.REJECTED, it) }
        val crc = FirmwareImage.crc32(img)
        drain()
        log("asking the display to accept ${img.size} bytes, CRC %08X".format(crc))
        if (!port.write(apc("w${img.size} %08X".format(crc)))) return Result(Stage.FAILED, "the display is not taking data")

        val hello = readUntil(3000, "fw: send", "fw: w<len>", "ignored")
        when {
            hello.contains("fw: send") -> Unit
            hello.contains("fw: w<len>") -> return Result(Stage.REJECTED, "the display refused that size", hello)
            hello.contains("ignored") -> return Result(Stage.REJECTED, "this display's firmware cannot update itself over USB - flash it once with the J1 cable", hello)
            else -> return Result(Stage.FAILED, "the display did not answer the update request", hello)
        }

        val chunk = 4096
        var sent = 0
        progress(0, img.size)
        while (sent < img.size) {
            val n = minOf(chunk, img.size - sent)
            if (!port.write(img, sent, n)) {
                return Result(Stage.FAILED, "the display stopped taking data at ${sent / 1024} KB - it keeps its old firmware", "")
            }
            sent += n
            progress(sent, img.size)
        }
        log("image sent, waiting for the display to check it")

        val end = readUntil(20000, "programming", "REJECTED", "timed out")
        return when {
            end.contains("programming") -> Result(Stage.PROGRAMMING, fwLine(end, "programming"), end)
            end.contains("REJECTED") -> Result(Stage.REJECTED, fwLine(end, "REJECTED"), end)
            end.contains("timed out") -> Result(Stage.FAILED, "the display timed out waiting for data - nothing changed", end)
            // all bytes went out and nothing came back: it may have started programming and dropped off USB before replying
            else -> Result(Stage.FAILED, "no reply after the image was sent - wait for the display to come back and check its version", end,
                           mayHaveStarted = true)
        }
    }
}
