package com.guardian.securitycenter

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** "Keep local devices direct": the AllowedIPs complement (TunnelRoutes.kt). The expected list was computed
 *  independently with Python's ipaddress (address_exclude + collapse_addresses) from the same exclusions. */
class TunnelRoutesTest {
    private val direct = TunnelRoutes.allowedIps(true)

    @Test fun fullTunnelWhenOff() = assertEquals("0.0.0.0/0, ::/0", TunnelRoutes.allowedIps(false))

    @Test fun exactComplementOfTheExclusions() {
        val expected = listOf("0.0.0.0/5", "8.0.0.0/7", "10.66.66.0/24", "11.0.0.0/8", "12.0.0.0/6", "16.0.0.0/4", "32.0.0.0/3", "64.0.0.0/2", "128.0.0.0/3", "160.0.0.0/5", "168.0.0.0/8", "169.0.0.0/9", "169.128.0.0/10", "169.192.0.0/11", "169.224.0.0/12", "169.240.0.0/13", "169.248.0.0/14", "169.252.0.0/15", "169.255.0.0/16", "170.0.0.0/7", "172.0.0.0/12", "172.32.0.0/11", "172.64.0.0/10", "172.128.0.0/9", "173.0.0.0/8", "174.0.0.0/7", "176.0.0.0/4", "192.0.0.0/9", "192.128.0.0/11", "192.160.0.0/13", "192.169.0.0/16", "192.170.0.0/15", "192.172.0.0/14", "192.176.0.0/12", "192.192.0.0/10", "193.0.0.0/8", "194.0.0.0/7", "196.0.0.0/6", "200.0.0.0/5", "208.0.0.0/4", "240.0.0.0/5", "248.0.0.0/6", "252.0.0.0/7", "254.0.0.0/8", "255.0.0.0/9", "255.128.0.0/10", "255.192.0.0/11", "255.224.0.0/12", "255.240.0.0/13", "255.248.0.0/14", "255.252.0.0/15", "255.254.0.0/16", "255.255.0.0/17", "255.255.128.0/18", "255.255.192.0/19", "255.255.224.0/20", "255.255.240.0/21", "255.255.248.0/22", "255.255.252.0/23", "255.255.254.0/24", "255.255.255.0/25", "255.255.255.128/26", "255.255.255.192/27", "255.255.255.224/28", "255.255.255.240/29", "255.255.255.248/30", "255.255.255.252/31", "255.255.255.254/32", "::/1", "8000::/2", "c000::/3", "e000::/4", "f000::/5", "f800::/6", "fe00::/9", "fec0::/10")
        assertEquals(expected, direct.split(", "))
    }

    @Test fun keepsTheTunnelSubnetCgnatAndPublicAddressesInside() {
        for (ip in listOf("10.66.66.1", "10.66.66.2", "10.66.66.255", "100.64.0.1", "100.101.188.108", "100.127.255.255",
                          "1.1.1.1", "8.8.8.8", "81.2.69.142", "172.15.255.255", "172.32.0.0", "192.167.255.255", "192.169.0.0",
                          "169.253.255.255", "223.255.255.255", "255.255.255.254", "2001:4860:4860::8888", "2606:4700::1111", "fec0::1"))
            assertTrue("$ip should go through home", TunnelRoutes.covers(direct, ip))
    }

    @Test fun localRangesHotspotsAndDiscoveryAreDirect() {
        for (ip in listOf("10.0.0.1", "10.66.65.255", "10.66.67.0", "10.217.43.12", "172.16.0.1", "172.31.255.255",
                          "192.168.0.1", "192.168.43.1", "192.168.1.32", "169.254.10.10", "224.0.0.251", "239.255.255.250",
                          "255.255.255.255", "fe80::1", "fd7a:115c:a1e0::1", "fc00::1", "ff02::fb"))
            assertFalse("$ip should be direct", TunnelRoutes.covers(direct, ip))
        assertTrue(TunnelRoutes.direct(direct, "192.168.43.0/24"))         // a Samsung hotspot subnet
        assertTrue(TunnelRoutes.direct(direct, "10.217.43.0/24"))          // a random 10.x hotspot subnet
        assertFalse(TunnelRoutes.direct(direct, "10.66.66.0/24"))
        assertFalse(TunnelRoutes.direct(direct, "100.64.0.0/10"))
    }

    @Test fun noOverlapsAndEveryBlockIsAligned() {
        val blocks = direct.split(", ").map { TunnelRoutes.parse(it) }.groupBy { it.bits }
        for ((_, bs) in blocks) {
            val sorted = bs.sortedBy { it.lo }
            for (i in 1 until sorted.size) assertTrue(sorted[i - 1].hi < sorted[i].lo)
        }
        val v4 = blocks.getValue(32).sumOf { it.hi - it.lo + java.math.BigInteger.ONE }
        val cut = listOf(1L shl 24, 1L shl 20, 1L shl 16, 1L shl 16, 1L shl 28, 1L).sum() - 256      // 10.66.66.0/24 comes back
        assertEquals(java.math.BigInteger.valueOf((1L shl 32) - cut), v4)
    }

    @Test fun keepListFollowsTheEnrolledAddress() {
        assertEquals("10.66.66.0/24", TunnelRoutes.subnet24("10.66.66.7/32"))
        assertEquals(null, TunnelRoutes.subnet24("fd00::7/128"))
        val other = TunnelRoutes.allowedIps(true, listOf("10.77.0.0/24"))
        assertTrue(TunnelRoutes.covers(other, "10.77.0.1"))
        assertFalse(TunnelRoutes.covers(other, "10.66.66.1"))
        assertEquals(direct, TunnelRoutes.allowedIps(true, listOf("10.66.66.0/24", "not-an-ip", "example.com")))
    }

    /** Away, the home PC's own home-network address is kept in the tunnel (the app's backup address), while the rest
     *  of the private ranges (a hotspot display) stays direct. */
    @Test fun homePcAddressStaysInTheTunnelAway() {
        val away = TunnelRoutes.allowedIps(true, listOf("10.66.66.0/24", "10.66.66.1/32", "192.168.1.32/32"))
        assertEquals(false, TunnelRoutes.direct(away, "192.168.1.32/32"))
        assertEquals(true, TunnelRoutes.direct(away, "192.168.43.0/24"))
        assertEquals(true, TunnelRoutes.direct(away, "192.168.1.33/32"))
    }
}
