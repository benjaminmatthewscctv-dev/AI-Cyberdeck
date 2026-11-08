package com.guardian.securitycenter

import android.security.NetworkSecurityPolicy
import java.net.URI

/**
 * Which node addresses the app's own Kotlin HTTP helpers (PhoneAlerts.request, NodeCheck) may call: the same rule as
 * lib/testing_phase.dart serverAllowed and the manifest's network security config.
 *  * https: always.
 *  * plain http, production build: only Guardian's tunnel address 10.66.66.1 (WireGuard already encrypts it) and
 *    loopback (res/xml/network_security_production.xml).
 *  * plain http, testing build (res/xml/network_security_testing.xml): also the home network (RFC 1918), Tailscale
 *    (100.x, *.ts.net) and local names; public internet names still need https.
 * Which build this is comes from Android itself: the testing config permits cleartext by default, production doesn't.
 */
object NodeAddress {
    val PRODUCTION_CLEARTEXT = setOf("10.66.66.1", "127.0.0.1", "localhost", "::1")

    /** True when this build's network config allows plain http by default (a testing build). */
    fun testingBuild(): Boolean = try { NetworkSecurityPolicy.getInstance().isCleartextTrafficPermitted } catch (_: Throwable) { false }

    fun allowed(url: String): Boolean = allowed(url, testingBuild())

    /** Pure rule, unit-tested in NodeAddressTest. */
    fun allowed(url: String, testing: Boolean): Boolean {
        val u = try { URI(url.trim()) } catch (_: Exception) { return false }
        val scheme = (u.scheme ?: "").lowercase()
        val host = (u.host ?: "").lowercase().removePrefix("[").removeSuffix("]")
        if (host.isEmpty()) return false
        if (scheme == "https") return true
        if (scheme != "http") return false
        if (host in PRODUCTION_CLEARTEXT) return true
        if (!testing) return false
        if (host.endsWith(".local") || host.endsWith(".lan") || host.endsWith(".ts.net") || !host.contains('.')) return true
        if (host.startsWith("10.") || host.startsWith("192.168.") || host.startsWith("100.")) return true
        val m = Regex("""^172\.(\d{1,2})\.""").find(host)
        if (m != null) { val second = m.groupValues[1].toIntOrNull() ?: 0; if (second in 16..31) return true }
        return false
    }
}
