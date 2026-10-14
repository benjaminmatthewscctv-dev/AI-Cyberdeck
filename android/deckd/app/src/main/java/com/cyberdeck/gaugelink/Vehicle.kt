package com.cyberdeck.gaugelink

import java.util.Locale

/**
 * The vehicle, as the display reads it (display firmware 1.4+, DiaGauge-FX/VEHICLE.md). The display does all the CAN work itself;
 * the phone only asks it through Display.command, so this works on every route:
 *
 *   Cv  ->  v obd=2 lock=0 rpm=812 spd=0 ect=88.0 ...          current values, metric
 *   Ck  ->  k <key> <unit> <min> <max> <src> <label...>  ...  k end      what each channel is
 *   Co  ->  obd on state=11bit ecus=1 pids=14 rate=22/s
 *
 * Nothing in VehicleData touches Android or the display, so the parsers are unit-tested on a PC (VehicleDataTest).
 */
object VehicleData {

    data class Values(val obd: Int?, val lock: Boolean?, val values: Map<String, Double>)

    data class Channel(val key: String, val unit: String, val min: Double, val max: Double, val src: String, val label: String)

    private val KEY = Regex("[a-z0-9_]{1,7}")

    /** The first `v ...` line of a Cv reply; null when there is none (not connected, or firmware that does not know Cv). */
    fun parseValues(reply: String?): Values? {
        val line = reply?.lineSequence()?.map { it.trim() }?.firstOrNull { it == "v" || it.startsWith("v ") } ?: return null
        var obd: Int? = null; var lock: Boolean? = null
        val values = LinkedHashMap<String, Double>()
        for (f in line.removePrefix("v").trim().split(' ', '\t')) {
            val kv = f.split('=', limit = 2)
            if (kv.size != 2) continue
            val k = kv[0].trim(); val v = kv[1].trim()
            when (k) {
                "obd" -> obd = v.toIntOrNull()
                "lock" -> lock = v == "1"
                else -> if (KEY.matches(k)) v.toDoubleOrNull()?.takeIf { it.isFinite() }?.let { values[k] = it }
            }
        }
        return Values(obd, lock, values)
    }

    /** The `k` lines of a Ck reply, in order; malformed lines are skipped. null when there is no `k` line at all. */
    fun parseChannels(reply: String?): List<Channel>? {
        val lines = reply?.lineSequence()?.map { it.trim() }?.filter { it.startsWith("k ") }?.toList() ?: return null
        if (lines.isEmpty()) return null
        val out = ArrayList<Channel>()
        for (l in lines) {
            val p = l.split(Regex("\\s+"), limit = 7)
            if (p.size >= 2 && p[1] == "end") break
            if (p.size < 6 || !KEY.matches(p[1])) continue
            val min = p[3].toDoubleOrNull() ?: continue
            val max = p[4].toDoubleOrNull() ?: continue
            out += Channel(p[1], p[2], min, max, p[5], p.getOrNull(6)?.trim().orEmpty().ifBlank { p[1] })
        }
        return out
    }

    /** The `obd ...` status line of a Co reply, or null. */
    fun parseObd(reply: String?): String? =
        reply?.lineSequence()?.map { it.trim() }?.firstOrNull { it.startsWith("obd ") || it == "obd" }

    /** The six gauge-page channels from a `Cg` reply, whatever words surround them; only keys in `known` when given. */
    fun parseGaugeChannels(reply: String?, known: Set<String> = emptySet()): List<String> {
        val line = reply?.lineSequence()?.map { it.trim() }?.firstOrNull { it.isNotEmpty() }
                       ?.replace(Regex("""\s*,\s*"""), ",") ?: return emptyList()
        // "gauges: rpm,spd,ect,..." - the comma list is the answer, the words around it are not keys
        val words = line.split(Regex("""\s+"""))
        val list = words.lastOrNull { it.contains(',') }?.substringAfterLast(':')?.substringAfterLast('=')?.split(',') ?: words
        return list.map { it.trim().trim(':', '=') }
            .filter { KEY.matches(it) && (known.isEmpty() || it in known) }.take(6)
    }

    /**
     * Firmware that knows the vehicle commands. This check is not a formality: older firmware reads `C<anything>` as "CAN at
     * <number> kbps", and `Cv` or `Co1` parse as 0 kbps - CAN OFF, saved. Polling `Cv` on old firmware would switch the bus off.
     */
    fun supports(id: Identity?): Boolean {
        if (id == null) return false
        if (id.code >= 15) return true                        // 1.3 is build 14; vehicle mode came with 1.4
        val parts = id.version.split('.')
        val major = parts.getOrNull(0)?.toIntOrNull() ?: return false
        val minor = parts.getOrNull(1)?.takeWhile { it.isDigit() }?.toIntOrNull() ?: 0
        return major > 1 || (major == 1 && minor >= 4)
    }

    // ---------------------------------------------------------------- units

    /** A value as shown: converted to imperial when asked (km/h -> mph, C -> F, kPa -> psi); everything else as it comes. */
    fun convert(value: Double, unit: String, imperial: Boolean): Pair<Double, String> {
        if (!imperial) return value to unit
        return when (unit) {
            "km/h", "kmh", "kph" -> value * 0.621371 to "mph"
            "C", "°C", "degC" -> value * 9.0 / 5.0 + 32.0 to "°F"
            "kPa", "kpa" -> value * 0.145038 to "psi"
            else -> value to unit
        }
    }

    /** At most one decimal, none for large whole-ish numbers like rpm. */
    fun format(value: Double): String =
        if (kotlin.math.abs(value) >= 100 || value == Math.rint(value)) String.format(Locale.US, "%.0f", value)
        else String.format(Locale.US, "%.1f", value)

    // ---------------------------------------------------------------- custom signals

    data class Signal(val key: String, val id: String, val start: String, val len: String, val bigEndian: Boolean, val signed: Boolean,
                      val scale: String, val offset: String, val unit: String, val min: String, val max: String, val label: String)

    /** The `Ca ...` command for a signal: (null, command), or (what is wrong with it, null). */
    fun addCommand(s: Signal): Pair<String?, String?> {
        fun bad(m: String) = m to null
        val key = s.key.trim()
        if (!KEY.matches(key)) return bad("the key must be 1-7 characters: a-z, 0-9 or _")
        val idText = s.id.trim().removePrefix("0x").removePrefix("0X")
        val id = idText.toLongOrNull(16) ?: return bad("the CAN id must be hex, like 0x3E9")
        if (id < 0 || id > 0x1FFFFFFF) return bad("the CAN id is out of range (at most 0x1FFFFFFF)")
        val start = s.start.trim().toIntOrNull() ?: return bad("start must be a bit number, 0-63")
        val len = s.len.trim().toIntOrNull() ?: return bad("length must be a number of bits, 1-32")
        if (start !in 0..63) return bad("start must be a bit number, 0-63")
        if (len !in 1..32) return bad("length must be 1-32 bits")
        val scale = s.scale.trim().toDoubleOrNull() ?: return bad("scale must be a number")
        val offset = s.offset.trim().toDoubleOrNull() ?: return bad("offset must be a number")
        val unit = s.unit.trim()
        if (unit.isEmpty() || unit.any { it.isWhitespace() }) return bad("the unit is one word, like kPa, C or %")
        val min = s.min.trim().toDoubleOrNull() ?: return bad("min must be a number")
        val max = s.max.trim().toDoubleOrNull() ?: return bad("max must be a number")
        if (max <= min) return bad("max must be larger than min")
        val label = s.label.trim().replace(Regex("\\s+"), " ")
        if (label.isEmpty()) return bad("give it a label")
        fun n(d: Double) = if (d == Math.rint(d) && kotlin.math.abs(d) < 1e12) d.toLong().toString() else d.toString()
        val cmd = "Ca $key 0x${id.toString(16).uppercase()} $start $len ${if (s.bigEndian) "be" else "le"} ${if (s.signed) "s" else "u"} " +
                  "${n(scale)} ${n(offset)} $unit ${n(min)} ${n(max)} $label"
        return null to cmd
    }
}

/**
 * What the phone currently knows about the vehicle, shared by the screen and the frame loops (FramePump reads `lock` to pause
 * mirroring while the car moves, even when the app itself is in the background).
 */
object Vehicle {
    /** null = not asked yet on this connection; false = firmware without vehicle support. */
    @Volatile var supported: Boolean? = null
    @Volatile private var lockSeen = false
    @Volatile private var lastOk = 0L
    @Volatile var last: VehicleData.Values? = null; private set
    @Volatile var lastPoll = 0L; private set

    /**
     * The drive lock holds: the display is not showing frames. Forgotten 5 s after the last good reading, so a link that drops while
     * the car moves cannot leave mirroring paused for good - the display enforces the lock itself anyway, this only saves sending.
     */
    val lock: Boolean get() = lockSeen && System.currentTimeMillis() - lastOk < 5000

    fun reset() { supported = null; lockSeen = false; last = null; lastPoll = 0L; lastOk = 0L }

    /** One Cv. Blocking. Only on firmware known to support it (see VehicleData.supports - old firmware would turn CAN off). */
    fun poll(): VehicleData.Values? {
        if (supported != true) return null
        lastPoll = System.currentTimeMillis()
        val v = VehicleData.parseValues(Display.command("Cv", 800, 120))
        if (v != null) { last = v; lockSeen = v.lock == true; lastOk = lastPoll }
        return v
    }
}
