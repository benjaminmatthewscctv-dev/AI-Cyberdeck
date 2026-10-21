package com.cyberdeck.bimo

import java.io.InputStream
import java.io.OutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * The BIMO display's ports and its framed mirror protocol ("BMR1": 12-byte header, little-endian length, then the payload).
 * Shared with the display firmware (V833-display firmware/mirror.c) and the Pi clients (clients/linux/bimo-mirror.py).
 */
object BimoProto {
    const val PORT_BEACON = 5832   // UDP: the display announces itself every second
    const val PORT_MIRROR = 5833   // TCP: screen in
    const val PORT_HUB = 5834      // TCP: JSON lines (telemetry, controls, gps, view)
    const val PORT_AUDIO = 5835    // TCP: raw S16LE mono 16 kHz in -> speaker + car line-out
    const val PORT_UPDATE = 5836   // TCP: firmware update (not used by the phone)

    const val T_JPEG = 1; const val T_HELLO = 2; const val T_PING = 3
    const val T_TOUCH = 4; const val T_KEY = 5; const val T_ACK = 6; const val T_PONG = 7; const val T_BYE = 8
    private val MAGIC = "BMR1".toByteArray()

    fun write(out: OutputStream, type: Int, payload: ByteArray, len: Int = payload.size) {
        val h = ByteBuffer.allocate(12).order(ByteOrder.LITTLE_ENDIAN)
        h.put(MAGIC); h.put(type.toByte()); h.put(0); h.putShort(0); h.putInt(len)
        out.write(h.array()); out.write(payload, 0, len)
    }

    /** One message: (type, payload), or null at EOF / bad magic. */
    fun read(inp: InputStream): Pair<Int, ByteArray>? {
        val h = ByteArray(12)
        if (!readFully(inp, h)) return null
        if (!(h[0] == 'B'.code.toByte() && h[1] == 'M'.code.toByte() && h[2] == 'R'.code.toByte() && h[3] == '1'.code.toByte())) return null
        val len = ByteBuffer.wrap(h).order(ByteOrder.LITTLE_ENDIAN).getInt(8)
        if (len < 0 || len > 4 * 1024 * 1024) return null
        val p = ByteArray(len)
        if (!readFully(inp, p)) return null
        return Pair(h[4].toInt() and 0xff, p)
    }

    private fun readFully(inp: InputStream, b: ByteArray): Boolean {
        var off = 0
        while (off < b.size) { val r = inp.read(b, off, b.size - off); if (r < 0) return false; off += r }
        return true
    }
}
