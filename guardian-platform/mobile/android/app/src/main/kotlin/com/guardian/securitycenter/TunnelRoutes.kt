package com.guardian.securitycenter

import java.math.BigInteger
import java.net.InetAddress

/**
 * AllowedIPs for the home tunnel, as plain math (no Android here, so it is unit-tested on the JVM: TunnelRoutesTest).
 *
 * "Keep local devices direct" (on by default): everything goes into the tunnel EXCEPT the local ranges, so a TV, a
 * printer, a display on the phone's own hotspot or the Wi-Fi the phone is on are reached directly instead of
 * phone → home PC → back. WireGuard (and GoBackend, which turns AllowedIPs into VpnService routes) only knows
 * "what goes in", so the exclusions are written as their exact complement, like the WireGuard app's "Exclude private IPs".
 *
 *  * Direct (left out of the tunnel): 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16 (home LANs and Samsung/Android hotspot
 *    subnets), 169.254.0.0/16 (link-local), 224.0.0.0/4 and 255.255.255.255/32 (mDNS/SSDP discovery for displays and
 *    casting); IPv6 fe80::/10, fc00::/7, ff00::/8.
 *  * Always kept in the tunnel: the tunnel's own subnet (10.66.66.0/24, so DNS to 10.66.66.1 is still filtered by
 *    Guardian) and 100.64.0.0/10 (carrier-grade NAT / Tailscale; it is simply not excluded).
 */
object TunnelRoutes {
    const val FULL = "0.0.0.0/0, ::/0"

    val DIRECT_V4 = listOf("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "224.0.0.0/4", "255.255.255.255/32")
    val DIRECT_V6 = listOf("fe80::/10", "fc00::/7", "ff00::/8")
    const val TUNNEL_SUBNET = "10.66.66.0/24"
    private val V4 = Regex("""^(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}$""")

    /** One CIDR block as an inclusive [lo, hi] range of [bits]-bit numbers. */
    data class Block(val bits: Int, val lo: BigInteger, val hi: BigInteger)

    fun parse(cidr: String): Block {
        val t = cidr.trim()
        val slash = t.indexOf('/')
        val host = if (slash < 0) t else t.substring(0, slash)
        require((host.contains(':') && host.all { it in '0'..'9' || it in 'a'..'f' || it in 'A'..'F' || it == ':' || it == '.' }) ||
            V4.matches(host)) { "not an address: $t" }
        val raw = InetAddress.getByName(host).address        // a literal only (checked above), so no DNS lookup
        val bits = raw.size * 8
        val prefix = if (slash < 0) bits else t.substring(slash + 1).toInt()
        require(prefix in 0..bits) { "bad prefix: $t" }
        val size = BigInteger.ONE.shiftLeft(bits - prefix)
        val lo = BigInteger(1, raw).divide(size).multiply(size)
        return Block(bits, lo, lo + size - BigInteger.ONE)
    }

    private fun format(bits: Int, lo: BigInteger, prefix: Int): String {
        val bytes = ByteArray(bits / 8)
        val b = lo.toByteArray()                                // big-endian, maybe with a leading sign byte
        for (i in bytes.indices) { val j = b.size - bytes.size + i; bytes[i] = if (j >= 0) b[j] else 0 }
        return InetAddress.getByAddress(bytes).hostAddress!!.let { if (bits == 128) compact6(it) else it } + "/$prefix"
    }

    /** Java prints 2000:0:0:0:0:0:0:0; WireGuard accepts that, but the short form reads better in logs and tests. */
    private fun compact6(s: String): String {
        val parts = s.substringBefore('%').split(':')
        var best = -1; var bestLen = 0; var i = 0
        while (i < parts.size) {
            if (parts[i] == "0") { var j = i; while (j < parts.size && parts[j] == "0") j++; if (j - i > bestLen && j - i > 1) { best = i; bestLen = j - i }; i = j } else i++
        }
        if (best < 0) return parts.joinToString(":")
        val head = parts.subList(0, best).joinToString(":"); val tail = parts.subList(best + bestLen, parts.size).joinToString(":")
        return "$head::$tail"
    }

    /** "192.168.43.17/24" → "192.168.43.0/24"; null when it is not an address. */
    fun normalize(cidr: String): String? = try {
        val b = parse(cidr)
        format(b.bits, b.lo, b.bits - (b.hi - b.lo + BigInteger.ONE).bitLength() + 1)
    } catch (_: Exception) { null }

    /** Sorted, merged, non-overlapping ranges. */
    private fun merge(rs: List<Pair<BigInteger, BigInteger>>): List<Pair<BigInteger, BigInteger>> {
        val out = ArrayList<Pair<BigInteger, BigInteger>>()
        for (r in rs.sortedBy { it.first }) {
            val last = out.lastOrNull()
            if (last != null && r.first <= last.second + BigInteger.ONE) out[out.size - 1] = last.first to maxOf(last.second, r.second)
            else out.add(r)
        }
        return out
    }

    /** [whole] minus [cut], as ranges. */
    private fun subtract(whole: Pair<BigInteger, BigInteger>, cut: List<Pair<BigInteger, BigInteger>>): List<Pair<BigInteger, BigInteger>> {
        val out = ArrayList<Pair<BigInteger, BigInteger>>()
        var start = whole.first
        for (c in merge(cut)) {
            if (c.second < start || c.first > whole.second) continue
            if (c.first > start) out.add(start to (c.first - BigInteger.ONE))
            start = maxOf(start, c.second + BigInteger.ONE)
            if (start > whole.second) return out
        }
        if (start <= whole.second) out.add(start to whole.second)
        return out
    }

    /** The fewest CIDR blocks that cover exactly [lo, hi]. */
    private fun toCidrs(bits: Int, lo0: BigInteger, hi: BigInteger): List<String> {
        val out = ArrayList<String>()
        var lo = lo0
        while (lo <= hi) {
            var size = if (lo.signum() == 0) bits else lo.lowestSetBit         // largest block aligned at lo
            while (size > 0 && lo + BigInteger.ONE.shiftLeft(size) - BigInteger.ONE > hi) size--
            out.add(format(bits, lo, bits - size))
            lo += BigInteger.ONE.shiftLeft(size)
        }
        return out
    }

    /** Everything ([bits]-bit space) minus [direct], plus [keep] back in. */
    private fun complement(bits: Int, direct: List<String>, keep: List<String>): List<String> {
        val all = BigInteger.ZERO to (BigInteger.ONE.shiftLeft(bits) - BigInteger.ONE)
        val cut = direct.map(::parse).filter { it.bits == bits }.map { it.lo to it.hi }
        val back = keep.map(::parse).filter { it.bits == bits }.map { it.lo to it.hi }
        return merge(subtract(all, cut) + back).flatMap { toCidrs(bits, it.first, it.second) }
    }

    /**
     * AllowedIPs for the tunnel. [direct] false → the full tunnel. [keep] = addresses that must stay in the tunnel even
     * inside a direct range (the tunnel's own subnet and its DNS server); defaults to 10.66.66.0/24.
     */
    fun allowedIps(direct: Boolean, keep: List<String> = listOf(TUNNEL_SUBNET)): String {
        if (!direct) return FULL
        val keepOk = keep.mapNotNull { k -> try { parse(k); k.trim() } catch (_: Exception) { null } }
        return (complement(32, DIRECT_V4, keepOk) + complement(128, DIRECT_V6, keepOk)).joinToString(", ")
    }

    /**
     * Split-tunnel scam shield routes: routes ONLY the Guardian tunnel subnet (10.66.66.0/24, for scam-filtering DNS
     * and the Guardian API) and any explicit [keep] addresses through WireGuard, while 100% of general internet
     * traffic (and the fallback DNS) goes straight out over the phone's own Wi-Fi / mobile data.
     */
    fun serviceOnlyIps(keep: List<String> = listOf(TUNNEL_SUBNET)): String {
        val keepOk = keep.mapNotNull { k -> try { parse(k); k.trim() } catch (_: Exception) { null } }
        if (keepOk.isEmpty()) return TUNNEL_SUBNET
        val v4 = merge(keepOk.map(::parse).filter { it.bits == 32 }.map { it.lo to it.hi }).flatMap { toCidrs(32, it.first, it.second) }
        val v6 = merge(keepOk.map(::parse).filter { it.bits == 128 }.map { it.lo to it.hi }).flatMap { toCidrs(128, it.first, it.second) }
        return (v4 + v6).ifEmpty { listOf(TUNNEL_SUBNET) }.joinToString(", ")
    }

    /** The /24 around a tunnel address such as "10.66.66.7/32" (IPv4 only), for [allowedIps]'s keep list. */
    fun subnet24(address: String): String? = try {
        val b = parse(address.substringBefore(',').substringBefore('/') + "/24")
        if (b.bits == 32) format(32, b.lo, 24) else null
    } catch (_: Exception) { null }

    /** Is [ip] inside one of the comma-separated CIDRs in [allowed]? (Used by the tests and to say whether a hotspot
     *  subnet is reached directly.) */
    fun covers(allowed: String, ip: String): Boolean {
        val x = try { parse(ip) } catch (_: Exception) { return false }
        return allowed.split(',').map { it.trim() }.filter { it.isNotEmpty() }.any { c ->
            try { val b = parse(c); b.bits == x.bits && x.lo >= b.lo && x.hi <= b.hi } catch (_: Exception) { false }
        }
    }

    /** Is a whole subnet [cidr] reached directly (none of it inside [allowed])? */
    fun direct(allowed: String, cidr: String): Boolean {
        val x = try { parse(cidr) } catch (_: Exception) { return false }
        return allowed.split(',').map { it.trim() }.filter { it.isNotEmpty() }.none { c ->
            try { val b = parse(c); b.bits == x.bits && b.lo <= x.hi && x.lo <= b.hi } catch (_: Exception) { false }
        }
    }
}
