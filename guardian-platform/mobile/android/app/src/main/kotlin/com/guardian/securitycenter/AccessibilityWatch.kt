package com.guardian.securitycenter

import android.content.Context
import android.content.pm.PackageManager
import android.provider.Settings
import org.json.JSONObject
import kotlin.concurrent.thread

/**
 * Area 4, phone side. A scammer on the phone talks the person into "allow accessibility" for a remote-control
 * app, which lets it see and drive the screen. Android has no broadcast for that, so the enabled accessibility
 * services are compared with a baseline on every app resume and every few minutes from MessageWatch.
 *
 * The first look seeds the baseline (whatever the person already had is trusted). A service from a package
 * that was not in the baseline → a local notification and a `computers/event {kind: accessibility_grant}` to
 * the node, which scores it like an unsigned remote tool and may arm the payment pause.
 */
object AccessibilityWatch {
    private const val PREFS = "sc_access"
    private val VENDOR = listOf("com.google.", "com.samsung.", "com.android.", "com.sec.", "android.")

    private fun enabled(ctx: Context): Set<String> {
        val acc = Settings.Secure.getString(ctx.contentResolver, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES) ?: ""
        return acc.split(":").map { it.substringBefore('/').trim() }.filter { it.isNotEmpty() && it != ctx.packageName }.toSet()
    }

    private fun label(ctx: Context, pkg: String): String = try {
        ctx.packageManager.getApplicationLabel(ctx.packageManager.getApplicationInfo(pkg, 0)).toString()
    } catch (_: PackageManager.NameNotFoundException) { pkg } catch (_: Exception) { pkg }

    @Synchronized
    fun check(ctx: Context) {
        val now = enabled(ctx)
        val p = ctx.getSharedPreferences(PREFS, 0)
        val baseline = p.getStringSet("baseline", null)
        p.edit().putStringSet("baseline", HashSet(now)).apply()           // a fresh set: SharedPreferences must not see the same instance
        if (baseline == null) return                                      // first look: trust what is already there
        val fresh = now.filter { it !in baseline && VENDOR.none { v -> it.startsWith(v) } }
        if (fresh.isEmpty()) return
        for (pkg in fresh) {
            val app = label(ctx, pkg)
            PhoneAlerts.notify(ctx, ("acc$pkg").hashCode(), "A new app was just given control of this phone's screen",
                "\"$app\" can now see and tap everything on this phone. If someone on the phone asked you to allow this, hang up: it is a scam. " +
                "Turn it off in Settings → Accessibility.")
            thread {
                try {
                    PhoneAlerts.post(ctx, "/api/f/computers/event", JSONObject()
                        .put("kind", "accessibility_grant").put("tool", app).put("machine", PhoneAlerts.phoneLabel()).put("signed", false))
                } catch (_: Throwable) { }
            }
        }
    }
}
