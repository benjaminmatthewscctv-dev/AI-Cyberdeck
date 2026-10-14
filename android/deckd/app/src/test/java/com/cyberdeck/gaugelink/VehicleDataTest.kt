package com.cyberdeck.gaugelink

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The vehicle card's parsing and units, against replies shaped as VEHICLE.md describes them - and the ways they go wrong. */
class VehicleDataTest {

    @Test fun valuesLine() {
        val v = VehicleData.parseValues("v obd=2 lock=0 rpm=812 spd=0 ect=88.0 boost=-35.2 oilp=310")!!
        assertEquals(2, v.obd); assertEquals(false, v.lock)
        assertEquals(812.0, v.values["rpm"]!!, 0.0); assertEquals(88.0, v.values["ect"]!!, 0.0); assertEquals(-35.2, v.values["boost"]!!, 1e-9)
        assertEquals(listOf("rpm", "spd", "ect", "boost", "oilp"), v.values.keys.toList())     // the display's order is kept
    }

    @Test fun valuesAmongOtherLinesAndOverTheFrameService() {
        // over deckhub or the link the reply's lines arrive joined with " | " and FrameService splits them again
        val v = VehicleData.parseValues("\r\nsomething else\nv obd=1 lock=1\n> ")!!
        assertEquals(1, v.obd); assertEquals(true, v.lock); assertTrue(v.values.isEmpty())
    }

    @Test fun valuesDefensive() {
        assertNull(VehicleData.parseValues(null))
        assertNull(VehicleData.parseValues(""))
        assertNull("old firmware reads Cv as a CAN command", VehicleData.parseValues("CAN off"))
        assertNull(VehicleData.parseValues("apc 'Cv' ignored (? for help)"))
        val v = VehicleData.parseValues("v obd=x lock rpm=abc spd=12 BAD=1 toolongkey=3 =5 tps=NaN")!!
        assertNull(v.obd); assertNull(v.lock)
        assertEquals(mapOf("spd" to 12.0), v.values)
        assertEquals(VehicleData.Values(null, null, emptyMap()), VehicleData.parseValues("v"))
    }

    @Test fun channels() {
        val reply = "k rpm rpm 0 8000 obd Engine speed\nk spd km/h 0 240 obd Speed\nk boost kPa -100 200 calc Boost\n" +
                    "k oilp kPa 0 700 sig Oil pressure\nk end\nk late x 0 1 obd After the end"
        val ch = VehicleData.parseChannels(reply)!!
        assertEquals(listOf("rpm", "spd", "boost", "oilp"), ch.map { it.key })
        assertEquals(VehicleData.Channel("oilp", "kPa", 0.0, 700.0, "sig", "Oil pressure"), ch[3])
        assertEquals(-100.0, ch[2].min, 0.0)
    }

    @Test fun channelsDefensive() {
        assertNull(VehicleData.parseChannels(null))
        assertNull(VehicleData.parseChannels("CAN off"))
        assertEquals(emptyList<VehicleData.Channel>(), VehicleData.parseChannels("k end"))
        val ch = VehicleData.parseChannels("k rpm rpm zero 8000 obd Engine\nk x\nk volt V 0 16 obd\nk end")!!
        assertEquals(1, ch.size)
        assertEquals("a missing label falls back to the key", "volt", ch[0].label)
    }

    @Test fun obdAndGaugeLines() {
        assertEquals("obd on state=11bit ecus=1 pids=14 rate=22/s", VehicleData.parseObd("obd on state=11bit ecus=1 pids=14 rate=22/s\r\n"))
        assertNull(VehicleData.parseObd("CAN off"))
        assertEquals(listOf("rpm", "spd", "ect", "boost", "volt", "iat"), VehicleData.parseGaugeChannels("gauges: rpm,spd,ect,boost,volt,iat"))
        assertEquals(listOf("rpm", "ect"), VehicleData.parseGaugeChannels("gauges rpm,foo,ect", setOf("rpm", "ect", "spd")))
        assertTrue(VehicleData.parseGaugeChannels(null).isEmpty())
    }

    @Test fun onlyFirmwareWithVehicleSupportIsPolled() {
        assertFalse(VehicleData.supports(null))
        assertFalse(VehicleData.supports(Identity("1.3", 14, Identity.DEFAULT_MAX, "")))
        assertTrue(VehicleData.supports(Identity("1.4", 15, Identity.DEFAULT_MAX, "")))
        assertTrue(VehicleData.supports(Identity("1.4-dev", 14, Identity.DEFAULT_MAX, "")))
        assertTrue(VehicleData.supports(Identity("2.0", 3, Identity.DEFAULT_MAX, "")))
        assertFalse(VehicleData.supports(Identity("?", 10, Identity.DEFAULT_MAX, "")))
    }

    @Test fun units() {
        assertEquals(100.0 to "km/h", VehicleData.convert(100.0, "km/h", imperial = false))
        VehicleData.convert(100.0, "km/h", true).let { assertEquals(62.1371, it.first, 1e-4); assertEquals("mph", it.second) }
        VehicleData.convert(100.0, "C", true).let { assertEquals(212.0, it.first, 1e-9); assertEquals("°F", it.second) }
        VehicleData.convert(-40.0, "C", true).let { assertEquals(-40.0, it.first, 1e-9) }
        VehicleData.convert(100.0, "kPa", true).let { assertEquals(14.5038, it.first, 1e-4); assertEquals("psi", it.second) }
        assertEquals(812.0 to "rpm", VehicleData.convert(812.0, "rpm", true))
        assertEquals(14.2 to "V", VehicleData.convert(14.2, "V", true))
        assertEquals("812", VehicleData.format(812.0)); assertEquals("88.5", VehicleData.format(88.5)); assertEquals("-35.2", VehicleData.format(-35.2))
        assertEquals("1234", VehicleData.format(1234.4))
    }

    private val good = VehicleData.Signal("oilp", "0x3e9", "16", "8", false, false, "4", "0", "kPa", "0", "700", "Oil pressure")

    @Test fun customSignalCommand() {
        assertEquals(null to "Ca oilp 0x3E9 16 8 le u 4 0 kPa 0 700 Oil pressure", VehicleData.addCommand(good))
        val t = VehicleData.addCommand(good.copy(key = "trans", id = "18FEF803", start = "40", bigEndian = true, signed = true, scale = "0.5",
                                                 offset = "-40", unit = "C", min = "-40", max = "150", label = "  Trans   temp "))
        assertEquals("Ca trans 0x18FEF803 40 8 be s 0.5 -40 C -40 150 Trans temp", t.second)
    }

    @Test fun customSignalProblems() {
        assertNotNull(VehicleData.addCommand(good.copy(key = "Oil P")).first)
        assertNotNull(VehicleData.addCommand(good.copy(key = "toolongkey")).first)
        assertNotNull(VehicleData.addCommand(good.copy(id = "xyz")).first)
        assertNotNull(VehicleData.addCommand(good.copy(id = "0x20000000")).first)
        assertNotNull(VehicleData.addCommand(good.copy(start = "64")).first)
        assertNotNull(VehicleData.addCommand(good.copy(len = "0")).first)
        assertNotNull(VehicleData.addCommand(good.copy(scale = "")).first)
        assertNotNull(VehicleData.addCommand(good.copy(unit = "k Pa")).first)
        assertNotNull(VehicleData.addCommand(good.copy(min = "700", max = "0")).first)
        assertNotNull(VehicleData.addCommand(good.copy(label = " ")).first)
    }

    // ---------------------------------------------------------------- the gauge link's /status and images

    @Test fun linkStatusNewAndOldShapes() {
        val new = GaugeLinkHttp.parseStatus(JSONObject("""{"link":"0.3","wifi_mode":"sta","ssid":"Phone","ip":"10.1.2.3",
            "display":{"version":"1.4","code":15},"job":{"running":true,"state":"writing","percent":42},"frame_owner":"tcp"}"""))
        assertEquals("0.3", new.link); assertEquals("sta", new.wifiMode); assertEquals("Phone", new.ssid); assertEquals("10.1.2.3", new.ip)
        assertEquals("1.4", new.displayVersion); assertEquals(15, new.displayCode)
        assertTrue(new.jobRunning); assertEquals(42, new.jobPercent); assertEquals("tcp", new.frameOwner)
        assertEquals("link 0.3  ·  sta  ·  Phone  ·  10.1.2.3  ·  display 1.4 (build 15)", new.summary())

        val old = GaugeLinkHttp.parseStatus(JSONObject("""{"link":"0.2","wifi":{"ssid":"Deck","ip":"192.168.1.9"},
            "display":{"version":"","code":0},"job":{"running":false,"state":"idle","percent":-1},"owner":"none"}"""))
        assertEquals("Deck", old.ssid); assertEquals("192.168.1.9", old.ip); assertEquals("", old.wifiMode)
        assertFalse(old.jobRunning); assertEquals("none", old.frameOwner)
        assertTrue(old.summary().contains("display version not known yet"))

        val empty = GaugeLinkHttp.parseStatus(JSONObject("{}"))
        assertEquals("", empty.link); assertFalse(empty.jobRunning); assertEquals(-1, empty.jobPercent)
    }

    @Test fun linkJobOutcome() {
        assertTrue(GaugeLinkHttp.jobSucceeded("the display is back, running 1.4 (build 15)"))
        assertTrue(GaugeLinkHttp.jobSucceeded("restored: the display runs 1.3 (build 14)"))
        assertFalse(GaugeLinkHttp.jobSucceeded("the display refused it: REJECTED"))
        assertFalse(GaugeLinkHttp.jobSucceeded("the display did not come back and there is no other known-good image here"))
    }

    @Test fun linkImages() {
        val esp = ByteArray(300_000).also { it[0] = 0xE9.toByte() }
        assertNull(GaugeLinkHttp.linkImageProblem(esp))
        assertNotNull("too small", GaugeLinkHttp.linkImageProblem(ByteArray(1000).also { it[0] = 0xE9.toByte() }))
        assertNotNull("not ESP32", GaugeLinkHttp.linkImageProblem(ByteArray(300_000)))
        val merged = esp.copyOf().also { it[0x8000] = 0xAA.toByte(); it[0x8001] = 0x50 }
        assertNotNull("merged image", GaugeLinkHttp.linkImageProblem(merged))
        val display = ByteArray(200_000).also { b ->
            fun put(o: Int, v: Long) { for (i in 0..3) b[o + i] = ((v shr (8 * i)) and 0xff).toByte() }
            put(0, 0x20080000L); put(4, 0x080002A5L)
        }
        assertTrue(GaugeLinkHttp.linkImageProblem(display)!!.contains("display firmware"))
    }
}
