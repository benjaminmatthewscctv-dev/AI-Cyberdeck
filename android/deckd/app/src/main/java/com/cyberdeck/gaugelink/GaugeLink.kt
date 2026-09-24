package com.cyberdeck.gaugelink

import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbEndpoint
import android.hardware.usb.UsbInterface
import android.hardware.usb.UsbManager
import java.io.ByteArrayOutputStream

/**
 * The DiaGauge FX display over USB, driven directly from the phone.
 *
 * The display runs our firmware and shows up as a plain CDC-ACM serial port (0483:5740), so there is no driver library here -
 * just the two bulk endpoints and two control requests. Commands are the same ones the PC tool (tools/deck.py) and deckd use:
 *
 *   ESC _ <cmd> ESC \          one command, answered with a line of text (`m` vitals, `S` stats, `G2` page 2, `b3` backlight ...)
 *   ESC _ J<len> ESC \ + JPEG  show a picture; the display answers "." when it is on screen, or an error line
 *
 * Two things learned the hard way on this display, both handled here:
 *  - it only transmits after the host raises DTR (SET_CONTROL_LINE_STATE), so without that every command looks ignored;
 *  - it has no reset line, and pushed faster than about 8 frames a second its decoder stops acknowledging and it wedges until it is
 *    power-cycled. So a frame is only sent once the previous one was acknowledged, and callers pace to 8 fps at most.
 *
 * One transaction at a time: the mirroring service and the buttons share this object, and `lock` keeps a command's reply from being
 * read as a frame's acknowledgement.
 */
object GaugeLink {
    const val VID = 0x0483
    const val PID = 0x5740
    const val MAX_FPS = 8

    private const val ESC = 0x1b
    private val lock = Any()
    private var conn: UsbDeviceConnection? = null
    private var dataIntf: UsbInterface? = null
    private var commIntf: UsbInterface? = null
    private var epIn: UsbEndpoint? = null
    private var epOut: UsbEndpoint? = null
    private val rx = ByteArray(512)

    @Volatile var device: UsbDevice? = null; private set
    val isOpen: Boolean get() = conn != null

    fun find(usb: UsbManager): UsbDevice? =
        usb.deviceList.values.firstOrNull { it.vendorId == VID && it.productId == PID }

    /** Opens the display. Returns null on success, otherwise what went wrong in words a user can act on. */
    fun open(usb: UsbManager, dev: UsbDevice): String? = synchronized(lock) {
        closeLocked()
        val c = usb.openDevice(dev) ?: return "Android refused to open the display (permission?)"
        var comm: UsbInterface? = null
        var data: UsbInterface? = null
        for (i in 0 until dev.interfaceCount) {
            val itf = dev.getInterface(i)
            when (itf.interfaceClass) {
                UsbConstants.USB_CLASS_COMM -> if (comm == null) comm = itf
                UsbConstants.USB_CLASS_CDC_DATA -> if (data == null) data = itf
            }
        }
        if (data == null) { c.close(); return "This device has no serial data interface - is it running the DiaGauge firmware?" }
        var inEp: UsbEndpoint? = null
        var outEp: UsbEndpoint? = null
        for (e in 0 until data.endpointCount) {
            val ep = data.getEndpoint(e)
            if (ep.type != UsbConstants.USB_ENDPOINT_XFER_BULK) continue
            if (ep.direction == UsbConstants.USB_DIR_IN) inEp = ep else outEp = ep
        }
        if (inEp == null || outEp == null) { c.close(); return "The display's serial interface has no bulk endpoints" }
        comm?.let { c.claimInterface(it, true) }
        if (!c.claimInterface(data, true)) { c.close(); return "The display is attached but did not finish setting up its USB serial port - unplug it for a few seconds and reconnect. If it keeps happening, its firmware needs recovering over the J1 cable." }

        val idx = comm?.id ?: 0
        // 115200 8N1 - the firmware ignores the rate on USB, but some hosts expect line coding to be set first
        val lineCoding = byteArrayOf(0x00, 0xC2.toByte(), 0x01, 0x00, 0x00, 0x00, 0x08)
        c.controlTransfer(0x21, 0x20, 0, idx, lineCoding, lineCoding.size, 500)
        // DTR + RTS: the firmware marks the port "open" only after this, and stays silent until then
        c.controlTransfer(0x21, 0x22, 0x0003, idx, null, 0, 500)

        conn = c; dataIntf = data; commIntf = comm; epIn = inEp; epOut = outEp; device = dev
        flushLocked()
        null
    }

    fun close() = synchronized(lock) { closeLocked() }

    private fun closeLocked() {
        val c = conn ?: return
        // lower DTR first: the display reports "no program has the port" to the WiFi link board inside it, which turns WiFi back on
        runCatching { c.controlTransfer(0x21, 0x22, 0x0000, commIntf?.id ?: 0, null, 0, 200) }
        runCatching { dataIntf?.let { c.releaseInterface(it) } }
        runCatching { commIntf?.let { c.releaseInterface(it) } }
        runCatching { c.close() }
        conn = null; dataIntf = null; commIntf = null; epIn = null; epOut = null; device = null
    }

    private fun apc(cmd: String): ByteArray {
        val body = cmd.toByteArray(Charsets.ISO_8859_1)
        return byteArrayOf(ESC.toByte(), '_'.code.toByte()) + body + byteArrayOf(ESC.toByte(), '\\'.code.toByte())
    }

    private fun writeLocked(data: ByteArray): Boolean {
        val c = conn ?: return false
        val ep = epOut ?: return false
        var off = 0
        while (off < data.size) {
            val n = minOf(16384, data.size - off)
            val w = c.bulkTransfer(ep, data, off, n, 3000)
            if (w <= 0) return false
            off += w
        }
        return true
    }

    private fun flushLocked() {
        val c = conn ?: return
        val ep = epIn ?: return
        repeat(40) { if (c.bulkTransfer(ep, rx, rx.size, 10) <= 0) return }
    }

    /** Collects the reply until the display has been quiet for `quietMs`, or `maxMs` has passed. */
    private fun readQuietLocked(maxMs: Long, quietMs: Long): String {
        val c = conn ?: return ""
        val ep = epIn ?: return ""
        val out = ByteArrayOutputStream()
        val t0 = System.currentTimeMillis()
        var last = t0
        while (System.currentTimeMillis() - t0 < maxMs) {
            val n = c.bulkTransfer(ep, rx, rx.size, 50)
            val now = System.currentTimeMillis()
            if (n > 0) { out.write(rx, 0, n); last = now }
            else if (out.size() > 0 && now - last > quietMs) break
        }
        return out.toString(Charsets.ISO_8859_1.name())
    }

    /** One command and its reply, e.g. command("m") for vitals. Returns null when the display is not connected or stopped answering. */
    fun command(cmd: String, maxMs: Long = 1500, quietMs: Long = 250): String? = synchronized(lock) {
        if (conn == null) return null
        flushLocked()
        if (!writeLocked(apc(cmd))) return null
        readQuietLocked(maxMs, quietMs).trim()
    }

    /** The display's firmware identity (firmware 1.0 and later), or null - for older firmware, or when it is not connected. */
    fun identify(): Identity? = Identity.parse(command("H", 1500, 200))

    /**
     * Raw access for the firmware updater, holding the lock the whole time so no frame or command can land in the middle of the
     * image. Returns null when the display is not connected.
     */
    fun <T> exclusive(block: (Port) -> T): T? = synchronized(lock) {
        val c = conn ?: return null
        val inEp = epIn ?: return null
        val outEp = epOut ?: return null
        block(object : Port {
            override fun write(data: ByteArray, off: Int, len: Int): Boolean {
                var p = off
                while (p < off + len) {
                    val w = c.bulkTransfer(outEp, data, p, minOf(16384, off + len - p), 5000)
                    if (w <= 0) return false
                    p += w
                }
                return true
            }
            override fun read(buf: ByteArray, timeoutMs: Int): Int = maxOf(0, c.bulkTransfer(inEp, buf, buf.size, timeoutMs))
        })
    }

    data class FrameResult(val ok: Boolean, val millis: Long, val error: String? = null)

    /** Shows one JPEG. It must be baseline, 800x480 at most, and ideally 4:2:0 - what Bitmap.compress produces. */
    fun sendFrame(jpeg: ByteArray, ackTimeoutMs: Long = 3000): FrameResult = synchronized(lock) {
        val t0 = System.currentTimeMillis()
        val c = conn ?: return FrameResult(false, 0, "not connected")
        val ep = epIn ?: return FrameResult(false, 0, "not connected")
        flushLocked()
        if (!writeLocked(apc("J${jpeg.size}")) || !writeLocked(jpeg)) {
            return FrameResult(false, System.currentTimeMillis() - t0, "the display stopped taking data")
        }
        val msg = StringBuilder()
        while (System.currentTimeMillis() - t0 < ackTimeoutMs) {
            val n = c.bulkTransfer(ep, rx, rx.size, 100)
            for (i in 0 until maxOf(n, 0)) {
                val b = rx[i].toInt() and 0xff
                if (b == '.'.code && msg.isEmpty()) return FrameResult(true, System.currentTimeMillis() - t0)
                msg.append(b.toChar())
                if (b == '\n'.code) return FrameResult(false, System.currentTimeMillis() - t0, msg.toString().trim().trimStart('!'))
            }
        }
        FrameResult(false, System.currentTimeMillis() - t0, "no acknowledgement")
    }
}
