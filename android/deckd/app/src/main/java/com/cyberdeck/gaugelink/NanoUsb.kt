package com.cyberdeck.gaugelink

import android.hardware.usb.UsbConstants
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbEndpoint
import android.hardware.usb.UsbInterface
import android.hardware.usb.UsbManager

/**
 * The gauge link's Arduino Nano ESP32 on this phone's USB-C port, for EspRom to flash.
 *
 * It shows up three ways:
 *  - 2341:0070  the sketch running (Arduino's TinyUSB serial port). The arduino-esp32 core restarts into the ROM bootloader when the
 *               host walks the serial control lines through esptool's reset pattern (USBCDC::_onLineState): RTS, then DTR+RTS, then
 *               DTR, then neither - so no button is needed. (This is also why the README warns never to let a PC tool toggle them.)
 *  - 303A:0009  the ROM bootloader on the USB-OTG port - where the sequence above lands.
 *  - 303A:1001  the ROM bootloader on USB-Serial/JTAG - where a Nano with a broken sketch lands when B1 is bridged to GND while
 *               it is reset (Arduino's recovery procedure). Here RTS is wired to the chip's reset, so it must stay low while flashing.
 */
object NanoUsb {
    const val ARDUINO_VID = 0x2341; const val NANO_ESP32_PID = 0x0070
    const val ESPRESSIF_VID = 0x303A; const val ROM_OTG_PID = 0x0009; const val USB_JTAG_PID = 0x1001

    fun isSketch(d: UsbDevice) = d.vendorId == ARDUINO_VID && d.productId == NANO_ESP32_PID
    fun isRom(d: UsbDevice) = d.vendorId == ESPRESSIF_VID && (d.productId == ROM_OTG_PID || d.productId == USB_JTAG_PID)
    fun isUsbJtag(d: UsbDevice) = d.vendorId == ESPRESSIF_VID && d.productId == USB_JTAG_PID

    fun findRom(usb: UsbManager): UsbDevice? = usb.deviceList.values.firstOrNull { isRom(it) }
    fun findSketch(usb: UsbManager): UsbDevice? = usb.deviceList.values.firstOrNull { isSketch(it) }

    class Cdc(private val c: UsbDeviceConnection, private val comm: UsbInterface?, private val data: UsbInterface,
              private val inEp: UsbEndpoint, private val outEp: UsbEndpoint) : Port {
        fun setLines(dtr: Boolean, rts: Boolean) {
            c.controlTransfer(0x21, 0x22, (if (dtr) 1 else 0) or (if (rts) 2 else 0), comm?.id ?: 0, null, 0, 500)
        }
        override fun write(data: ByteArray, off: Int, len: Int): Boolean {
            var p = off
            while (p < off + len) {
                val w = c.bulkTransfer(outEp, data, p, minOf(16384, off + len - p), 5000)
                if (w <= 0) return false
                p += w
            }
            return true
        }
        override fun read(buf: ByteArray, timeoutMs: Int): Int = c.bulkTransfer(inEp, buf, buf.size, maxOf(1, timeoutMs)).coerceAtLeast(0)
        fun close() {
            runCatching { c.releaseInterface(data) }; runCatching { comm?.let { c.releaseInterface(it) } }; runCatching { c.close() }
        }
    }

    /** Opens the device's CDC serial interface. Throws with a message a user can act on. */
    fun open(usb: UsbManager, dev: UsbDevice): Cdc {
        val c = usb.openDevice(dev) ?: throw EspRom.RomError("Android would not open the Nano (USB permission?)")
        var comm: UsbInterface? = null; var data: UsbInterface? = null
        for (i in 0 until dev.interfaceCount) {
            val itf = dev.getInterface(i)
            when (itf.interfaceClass) {
                UsbConstants.USB_CLASS_COMM -> if (comm == null) comm = itf
                UsbConstants.USB_CLASS_CDC_DATA -> if (data == null) data = itf
            }
        }
        val d = data ?: run { c.close(); throw EspRom.RomError("the Nano shows no serial interface") }
        var inEp: UsbEndpoint? = null; var outEp: UsbEndpoint? = null
        for (e in 0 until d.endpointCount) {
            val ep = d.getEndpoint(e)
            if (ep.type != UsbConstants.USB_ENDPOINT_XFER_BULK) continue
            if (ep.direction == UsbConstants.USB_DIR_IN) inEp = ep else outEp = ep
        }
        if (inEp == null || outEp == null) { c.close(); throw EspRom.RomError("the Nano's serial interface has no bulk endpoints") }
        comm?.let { c.claimInterface(it, true) }
        if (!c.claimInterface(d, true)) { c.close(); throw EspRom.RomError("could not claim the Nano's serial port - unplug it and try again") }
        return Cdc(c, comm, d, inEp, outEp)
    }

    /** Restarts a running sketch into the ROM bootloader (it re-appears as 303A:0009 about a second later). */
    fun rebootToRom(usb: UsbManager, dev: UsbDevice) {
        val p = open(usb, dev)
        try {
            // (0,0) first puts the core's line-state machine back at its start; then esptool's pattern
            for ((dtr, rts) in listOf(false to false, false to true, true to true, true to false, false to false)) {
                p.setLines(dtr, rts); Thread.sleep(60)
            }
        } finally { p.close() }
    }
}
