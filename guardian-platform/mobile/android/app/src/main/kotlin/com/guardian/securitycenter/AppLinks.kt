package com.guardian.securitycenter

import android.app.Activity
import android.content.ContentProvider
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.database.Cursor
import android.database.MatrixCursor
import android.net.Uri
import android.os.Bundle
import org.json.JSONArray

/**
 * Two apps, one codebase (build 17): Security Center (com.guardian.securitycenter, the "security" flavor) and Guardian
 * Money (com.guardian.money, the "money" flavor). Both are signed with the same key, and everything that passes
 * between them is limited to that key:
 *
 *  * Which app this is: [isMoney] (the package name; no BuildConfig needed).
 *  * "Is the other app here?" is [installed]: the package AND the same signing key. An app that only borrows the
 *    package name is not the other app: it is never opened, and it never makes Security Center step back.
 *  * Opening the other app at a screen: [open] hands an app route ("money.approvals", "protect.calls"…) to the other
 *    app's [RouteActivity], which only an app with the signature permission [PERMISSION_LINK] can start. The route is
 *    kept in that app's private storage and taken once by its MainActivity ([takeRoute]); nothing rides on the
 *    launcher intent, so no other app can steer either app to a screen.
 *  * Sharing this phone's Guardian link with Guardian Money: [LinkShareActivity] in Security Center hands over the node
 *    addresses and the device token, so purchases stay under the same family member and nobody pairs twice. Only an
 *    app with the signature permission can ask, and only Guardian Money (the caller's package is checked too).
 *  * Who posts purchase notifications: Security Center asks Guardian Money "are you linked, allowed to notify, and
 *    did your 15-minute check reach the node lately?" ([moneyReady] reads [MoneyStatusProvider], which only an app
 *    with the signature permission can read). Security Center steps back only on a yes; a Money app that was
 *    installed but never opened, lost its link, may not notify, or went quiet never silences Security Center.
 *    Nothing can tell Security Center to stop from outside: it asks, it is never told.
 */
object AppLinks {
    const val SECURITY = "com.guardian.securitycenter"
    const val MONEY = "com.guardian.money"
    const val EXTRA_ROUTE = "guardian_route"
    const val PERMISSION_LINK = "com.guardian.permission.SHARE_LINK"
    const val LINK_REQUEST = 4702
    private const val PREFS = "guardian_apps"
    /** Guardian Money checks in every 15 minutes while it works; three missed hours and Security Center takes over again. */
    const val READY_FRESH_MS = 3L * 60 * 60 * 1000
    private val ROUTE_OK = Regex("""^[A-Za-z0-9._:+@ /-]{1,200}$""")

    fun isMoney(ctx: Context): Boolean = ctx.packageName == MONEY

    fun other(ctx: Context): String = if (isMoney(ctx)) SECURITY else MONEY

    private fun known(pkg: String) = pkg == SECURITY || pkg == MONEY

    /** The package is installed and signed with this app's key. */
    fun installed(ctx: Context, pkg: String): Boolean {
        if (!known(pkg)) return false
        return try {
            ctx.packageManager.getPackageInfo(pkg, 0)
            ctx.packageManager.checkSignatures(ctx.packageName, pkg) == PackageManager.SIGNATURE_MATCH
        } catch (_: Exception) { false }
    }

    /** Bring [pkg] to the front, at [route] when given. False when it isn't installed (or isn't ours). */
    fun open(ctx: Context, pkg: String, route: String?): Boolean {
        if (!installed(ctx, pkg)) return false
        return try {
            if (!route.isNullOrBlank() && ROUTE_OK.matches(route)) {
                ctx.startActivity(Intent().setClassName(pkg, "$SECURITY.RouteActivity").putExtra(EXTRA_ROUTE, route)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            } else {
                val i = ctx.packageManager.getLaunchIntentForPackage(pkg) ?: return false
                ctx.startActivity(i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP))
            }
            true
        } catch (_: Exception) { false }            // not there after all, or (an older build) no RouteActivity yet
    }

    // ---- a route handed over by the other app: kept privately, taken once
    fun putRoute(ctx: Context, route: String?) {
        if (route == null || !ROUTE_OK.matches(route)) return
        ctx.getSharedPreferences(PREFS, 0).edit().putString("route", route).putLong("route_at", System.currentTimeMillis()).apply()
    }

    fun takeRoute(ctx: Context): String? {
        val p = ctx.getSharedPreferences(PREFS, 0)
        val r = p.getString("route", null) ?: return null
        val fresh = System.currentTimeMillis() - p.getLong("route_at", 0) < 60_000      // a hand-over is acted on at once
        p.edit().remove("route").remove("route_at").apply()
        return if (fresh) r else null
    }

    // ---- the link handoff
    /** Guardian Money asks Security Center for the link (the answer arrives in MainActivity.onActivityResult).
     *  Null when the request went out, else the error word. */
    fun requestLink(activity: Activity): String? {
        if (!installed(activity, SECURITY)) return "not_installed"
        val i = Intent().setClassName(SECURITY, "$SECURITY.LinkShareActivity")
        return try { activity.startActivityForResult(i, LINK_REQUEST); null }
        catch (_: SecurityException) { "not_allowed" }
        catch (_: Exception) { "not_installed" }                  // a Security Center from before build 17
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

    // ---- who posts purchase notifications
    const val STATUS_AUTHORITY = "$MONEY.status"

    /** Guardian Money notes for itself that it reached the node and may notify (its 15-minute check, and the app
     *  while it is open), or that it cannot any more. No-op in Security Center. */
    fun reportReady(ctx: Context, ready: Boolean) {
        if (!isMoney(ctx)) return
        ctx.getSharedPreferences(PREFS, 0).edit().putLong("ok_at", if (ready) System.currentTimeMillis() else 0L).apply()
    }

    /** Guardian Money's own answer, computed when it is asked: linked, allowed to notify right now, and its check
     *  reached the node within [READY_FRESH_MS]. */
    fun localReady(ctx: Context): Boolean {
        if (!isMoney(ctx) || currentLink(ctx) == null || !PurchaseAlerts.allowed(ctx)) return false
        val at = ctx.getSharedPreferences(PREFS, 0).getLong("ok_at", 0L)
        val age = System.currentTimeMillis() - at
        return at > 0 && age >= 0 && age < READY_FRESH_MS
    }

    /** Security Center: Guardian Money is here, ours, and says it is ready. Only then does Security Center stop
     *  posting purchase notifications. Any doubt (not installed, another signer, no answer) is a no. */
    fun moneyReady(ctx: Context): Boolean {
        if (isMoney(ctx) || !installed(ctx, MONEY)) return false
        return try {
            ctx.contentResolver.query(Uri.parse("content://$STATUS_AUTHORITY/ready"), null, null, null, null)?.use { c ->
                c.moveToFirst() && c.getInt(0) == 1
            } ?: false
        } catch (_: Exception) { false }
    }

    /** The package an APK file really is, before it is handed to Android's installer (UpdateInstaller). */
    fun apkPackage(ctx: Context, path: String): String? = try {
        ctx.packageManager.getPackageArchiveInfo(path, 0)?.packageName
    } catch (_: Exception) { null }
}

/**
 * Security Center's side of the link handoff: no UI, answers at once. Declared only in the security flavor's manifest,
 * exported but guarded by the signature permission, and it refuses any caller but Guardian Money.
 */
class LinkShareActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val caller = callingActivity?.packageName
        val out = Intent()
        if (caller != AppLinks.MONEY || !AppLinks.installed(this, AppLinks.MONEY)) {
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

/**
 * "Open at this screen", from the other app (both flavors). Exported, but only an app holding the signature
 * permission can start it. It keeps the route privately and brings this app's MainActivity forward, which takes it.
 */
class RouteActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (savedInstanceState == null) {                                   // never replayed when Android recreates it
            AppLinks.putRoute(this, intent?.getStringExtra(AppLinks.EXTRA_ROUTE))
            try {
                // the same intent the launcher uses, so Android brings the running app forward instead of stacking a second one
                val launch = packageManager.getLaunchIntentForPackage(packageName) ?: Intent(this, MainActivity::class.java)
                startActivity(launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP))
            } catch (_: Exception) { }
        }
        finish()
    }
}

/**
 * Guardian Money only (declared in the money flavor's manifest): answers "are you ready to post the purchase
 * notifications?" with one row, one column (1 or 0). Read-only, and readable only with the signature permission; it
 * also checks that the asker is Security Center signed with this app's key. It holds no data and accepts no writes.
 */
class MoneyStatusProvider : ContentProvider() {
    override fun onCreate(): Boolean = true

    override fun query(uri: Uri, projection: Array<out String>?, selection: String?, selectionArgs: Array<out String>?, sortOrder: String?): Cursor {
        val ctx = context
        val ours = ctx != null && callingPackage == AppLinks.SECURITY && AppLinks.installed(ctx, AppLinks.SECURITY)
        return MatrixCursor(arrayOf("ready")).apply { addRow(arrayOf<Any>(if (ours && AppLinks.localReady(ctx!!)) 1 else 0)) }
    }

    override fun getType(uri: Uri): String? = null
    override fun insert(uri: Uri, values: ContentValues?): Uri? = null
    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<out String>?): Int = 0
    override fun update(uri: Uri, values: ContentValues?, selection: String?, selectionArgs: Array<out String>?): Int = 0
}
