package com.guardian.securitycenter

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Part 9 P1: the Kotlin helpers use the same node-address rule as lib/testing_phase.dart serverAllowed. */
class NodeAddressTest {
    @Test fun httpsIsAlwaysFine() {
        for (t in listOf(true, false)) {
            assertTrue(NodeAddress.allowed("https://smith-home.duckdns.org:8443", t))
            assertTrue(NodeAddress.allowed("https://laptop.example.ts.net", t))
            assertTrue(NodeAddress.allowed("https://192.168.1.32:8443", t))
        }
    }

    @Test fun productionAllowsPlainHttpOnlyToTheTunnelAndLoopback() {
        assertTrue(NodeAddress.allowed("http://10.66.66.1:8080", false))
        assertTrue(NodeAddress.allowed("http://127.0.0.1:8080", false))
        assertTrue(NodeAddress.allowed("http://localhost:8080", false))
        assertTrue(NodeAddress.allowed("http://[::1]:8080", false))
        assertFalse(NodeAddress.allowed("http://192.168.1.32:8080", false))
        assertFalse(NodeAddress.allowed("http://10.66.66.2:8080", false))
        assertFalse(NodeAddress.allowed("http://100.101.188.108:8080", false))
        assertFalse(NodeAddress.allowed("http://laptop.example.ts.net", false))
        assertFalse(NodeAddress.allowed("http://smith-home.duckdns.org:8443", false))
    }

    @Test fun testingAlsoAllowsTheHomeNetworkButNeverPublicNames() {
        assertTrue(NodeAddress.allowed("http://192.168.1.32:8080", true))
        assertTrue(NodeAddress.allowed("http://100.101.188.108:8080", true))
        assertTrue(NodeAddress.allowed("http://172.20.0.4:8080", true))
        assertTrue(NodeAddress.allowed("http://deckhub:8081", true))
        assertFalse(NodeAddress.allowed("http://172.40.0.4:8080", true))
        assertFalse(NodeAddress.allowed("http://smith-home.duckdns.org:8443", true))
        assertFalse(NodeAddress.allowed("http://evil.example", true))
    }

    @Test fun junkIsRefused() {
        for (t in listOf(true, false)) {
            assertFalse(NodeAddress.allowed("ftp://127.0.0.1", t))
            assertFalse(NodeAddress.allowed("not a url", t))
            assertFalse(NodeAddress.allowed("https://", t))
            assertFalse(NodeAddress.allowed("", t))
        }
    }
}
