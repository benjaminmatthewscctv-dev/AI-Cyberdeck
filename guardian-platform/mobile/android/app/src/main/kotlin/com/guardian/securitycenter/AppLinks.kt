package com.guardian.securitycenter

import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import org.json.JSONArray

/**
 * Two apps, one codebase (build 17): Security Center (com.guardian.securitycenter, the "security" flavor) and Guardian
 * Money (com.guardian.money, the "money" flavor). Both are signed with the same key.
 *
 *  * Which app this is: [isMoney] (the package name; no BuildConfig needed).
 *  * Opening the other app at a screen: [open] with an app route ("money.approvals", "protect.calls"…); the route rides
 *    in [EXTRA_ROUTE] and the other app's router opens it (MainActivity "guardian/apps" channel).
 *  * Sharing this phone's Guardian link with Guardian Money: [LinkShareActivity] in Security Center hands over the node
 *    addresses and the device token, so purchases stay under the same family member and nobody pairs twice.
 *    Only an app signed with the same key can ask (the signature permission [PERMISSION_LINK]), and only Guardian Money
 *    (the caller's package is checked too).
 */
object AppLinks {
    const val SECURITY = "com.guardian.securitycenter"
    const val MONEY = "com.guardian.money"
    const val EXTRA_ROUTE = "guardian_route"
    const val PERMISSION_LINK = "com.guardian.permission.SHARE_LINK"
    const val LINK_REQUEST = 4702

    fun isMoney(ctx: Context): Boolean = ctx.packageName == MONEY

    fun other(ctx: Context): String = if (isMoney(ctx)) SECURITY else MONEY

    fun installed(ctx: Context, pkg: String): Boolean = try {
        ctx.packageManager.getPackageInfo(pkg, 0); true
    } catch (_: PackageManager.NameNotFoundException) { false } catch (_: Exception) { false }

    /** Bring [pkg] to the front, at [route] when given. False when it isn't installed. */
    fun open(ctx: Context, pkg: String, route: String?): Boolean {
        if (pkg != SECURITY && pkg != MONEY) return false
        val i = ctx.packageManager.getLaunchIntentForPackage(pkg) ?: return false
        i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        if (!route.isNullOrBlank()) i.putExtra(EXTRA_ROUTE, route.take(200))
        return try { ctx.startActivity(i); true } catch (_: ActivityNotFoundException) { false }
    }

    /** Guardian Money asks Security Center for the link (the answer arrives in MainActivity.onActivityResult). */
    fun requestLink(activity: Activity): Boolean {
        val i = Intent().setClassName(SECURITY, "$SECURITY.LinkShareActivity")
        return try { activity.startActivityForResult(i, LINK_REQUEST); true } catch (_: Exception) { false }
    }

    /** This app's link from shared_preferences: {servers, token}, or null when the phone isn't linked. */
    fun currentLink(ctx: Context): Map<String, Any>? {
        val p = ctx.getSharedPreferences("FlutterSharedPreferences", 0)
        val token = p.getString("flutter.token", null)?.takeIf { it.isNotEmpty() } ?: return null
        val servers = LinkedHashSet<String>()
        p.getString("flutter.servers", null)?.let { raw ->
            val i = raw.indexOf('[')
            if (i >= 0) try { val a = JSONArray(raw.substring(i)); for (k in 0 until a.length()) servers.add(a.getString(k).trimEnd('/')) } catch (_: Exception) {}
        }
        p.getString("flutter.server", null)?.trimEnd('/')?.takeIf { it.isNotEmpty() }?.let { servers.add(it) }
        if (servers.isEmpty()) return null
        return mapOf("servers" to servers.toList(), "token" to token)
    }

    /** The answer [LinkShareActivity] put in its result Intent, for Flutter. */
    fun linkFromResult(resultCode: Int, data: Intent?): Map<String, Any?> {
        if (resultCode != Activity.RESULT_OK || data == null) {
            return mapOf("ok" to false, "error" to (data?.getStringExtra("error") ?: "cancelled"))
        }
        val token = data.getStringExtra("token") ?: ""
        val servers = data.getStringArrayListExtra("servers") ?: arrayListOf()
        if (token.isEmpty() || servers.isEmpty()) return mapOf("ok" to false, "error" to "not_linked")
        return mapOf("ok" to true, "token" to token, "servers" to servers)
    }
}

/**
 * Security Center's side of the handoff: no UI, answers at once. Declared only in the security flavor's manifest,
 * exported but guarded by the signature permission, and it refuses any caller but Guardian Money.
 */
class LinkShareActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val caller = callingActivity?.packageName
        val out = Intent()
        if (caller != AppLinks.MONEY) {
            setResult(RESULT_CANCELED, out.putExtra("error", "not_allowed"))
        } else {
            val link = AppLinks.currentLink(this)
            if (link == null) {
                setResult(RESULT_CANCELED, out.putExtra("error", "not_linked"))
            } else {
                @Suppress("UNCHECKED_CAST")
                out.putStringArrayListExtra("servers", ArrayList(link["servers"] as List<String>))
                out.putExtra("token", link["token"] as String)
                setResult(RESULT_OK, out)
            }
        }
        finish()
    }
}
