package com.guardian.securitycenter

import android.app.Application

/**
 * The app's process entry point. Part 6: Android's "Always-on VPN" can start the WireGuard library's VPN service in a
 * fresh process (at boot, after an app update). GoBackend only reports that through a callback kept in a static field,
 * read when the service starts, so it is installed here before anything else runs (HomeTunnel.installAlwaysOn).
 */
class GuardianApp : Application() {
    override fun onCreate() {
        super.onCreate()
        if (!AppLinks.isMoney(this)) try { HomeTunnel.installAlwaysOn(this) } catch (_: Throwable) { }
    }
}
