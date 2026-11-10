package com.guardian.securitycenter

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import org.json.JSONArray
import org.json.JSONObject
import kotlin.concurrent.thread

/**
 * Part 3 #11: the app-install guard. When an app is installed or replaced, read ONLY that package's requested
 * permissions and where it came from (`getInstallSourceInfo`), post them to the node (`/api/f/downloads/scan`,
 * kind "apk", machine = this phone) and queue the verdict for the keep / delete card.
 *
 * Why a runtime receiver: Android 8+ does not deliver PACKAGE_ADDED / PACKAGE_REPLACED to manifest-declared
 * receivers, so the receiver is registered from the long-lived notification listener (MessageWatch, alive while
 * notification access is on) and from MainActivity while the app is open. Package visibility for the new app comes
 * from the `<queries>` intent for launcher apps in the manifest — never QUERY_ALL_PACKAGES.
 */
object InstallGuard {
    private const val PREFS = "sc_install"
    private val STORES = setOf("com.android.vending", "com.google.android.packageinstaller", "com.android.packageinstaller",
        "com.sec.android.app.samsungapps", "com.amazon.venezia", "com.huawei.appmarket")

    /** Permissions that matter for scoring: scam apps combine these. Everything requested is still sent for the node to score. */
    private val INTERESTING = setOf("android.permission.BIND_ACCESSIBILITY_SERVICE", "android.permission.SYSTEM_ALERT_WINDOW", "android.permission.READ_SMS",
        "android.permission.RECEIVE_SMS", "android.permission.SEND_SMS", "android.permission.READ_CONTACTS", "android.permission.READ_CALL_LOG",
        "android.permission.RECORD_AUDIO", "android.permission.CAMERA", "android.permission.BIND_DEVICE_ADMIN", "android.permission.BIND_VPN_SERVICE",
        "android.permission.REQUEST_INSTALL_PACKAGES", "android.permission.BIND_NOTIFICATION_LISTENER_SERVICE", "android.permission.READ_PHONE_STATE",
        "android.permission.CALL_PHONE", "android.permission.ACCESS_FINE_LOCATION", "android.permission.ACCESS_COARSE_LOCATION")

    private fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, 0)
    fun enabled(ctx: Context): Boolean = prefs(ctx).getBoolean("on", true)
    fun setEnabled(ctx: Context, on: Boolean) = prefs(ctx).edit().putBoolean("on", on).apply()

    private val receiver = object : BroadcastReceiver() {
        override fun onReceive(c: Context, i: Intent) {
            val pkg = i.data?.schemeSpecificPart ?: return
            if (i.action != Intent.ACTION_PACKAGE_ADDED && i.action != Intent.ACTION_PACKAGE_REPLACED) return
            if (i.getBooleanExtra(Intent.EXTRA_REPLACING, false) && i.action == Intent.ACTION_PACKAGE_ADDED) return   // the REPLACED broadcast follows
            // Guardian's own other app (the right package AND signed with this app's key) is not "a new app worth a
            // second look". A look-alike with the same package name but another signer still gets the card.
            if (AppLinks.installed(c, pkg)) return
            try { onInstalled(c.applicationContext, pkg) } catch (_: Throwable) { }
        }
    }
    private val registered = HashSet<Int>()

    /** Register on [ctx] once (keyed by the context, since the service and the activity each hold one). */
    fun register(ctx: Context) {
        synchronized(registered) { if (!registered.add(System.identityHashCode(ctx))) return }
        try {
            val f = IntentFilter().apply { addAction(Intent.ACTION_PACKAGE_ADDED); addAction(Intent.ACTION_PACKAGE_REPLACED); addDataScheme("package") }
            if (Build.VERSION.SDK_INT >= 33) ctx.registerReceiver(receiver, f, Context.RECEIVER_EXPORTED) else ctx.registerReceiver(receiver, f)
        } catch (_: Exception) { synchronized(registered) { registered.remove(System.identityHashCode(ctx)) } }
    }

    fun unregister(ctx: Context) {
        synchronized(registered) { if (!registered.remove(System.identityHashCode(ctx))) return }
        try { ctx.unregisterReceiver(receiver) } catch (_: Exception) { }
    }

    /** What the node is told about one package: name, label, permissions, installer, store-signed, kind apk, machine. */
    fun describe(ctx: Context, pkg: String): JSONObject? {
        val pm = ctx.packageManager
        val info = try {
            if (Build.VERSION.SDK_INT >= 33) pm.getPackageInfo(pkg, PackageManager.PackageInfoFlags.of(PackageManager.GET_PERMISSIONS.toLong()))
            else @Suppress("DEPRECATION") pm.getPackageInfo(pkg, PackageManager.GET_PERMISSIONS)
        } catch (_: Exception) { return null }
        val perms = (info.requestedPermissions ?: emptyArray()).filterNotNull()
        var installer = ""
        try {
            installer = if (Build.VERSION.SDK_INT >= 30) {
                val s = pm.getInstallSourceInfo(pkg); s.installingPackageName ?: s.initiatingPackageName ?: ""
            } else @Suppress("DEPRECATION") (pm.getInstallerPackageName(pkg) ?: "")
        } catch (_: Exception) { }
        val label = try { pm.getApplicationLabel(info.applicationInfo!!).toString() } catch (_: Exception) { pkg }
        val system = try { (info.applicationInfo!!.flags and android.content.pm.ApplicationInfo.FLAG_SYSTEM) != 0 } catch (_: Exception) { false }
        if (system) return null
        return JSONObject().put("name", pkg).put("label", label).put("permissions", JSONArray(perms)).put("installer", installer)
            .put("signed_by_store", installer in STORES).put("kind", "apk").put("machine", PhoneAlerts.phoneLabel())
            .put("interesting", JSONArray(perms.filter { it in INTERESTING }))
    }

    /** Rules-first local verdict when the node cannot be reached: the combinations the contract names. */
    fun localVerdict(perms: List<String>, fromStore: Boolean): Pair<String, List<String>> {
        val p = perms.toSet()
        val findings = ArrayList<String>()
        val acc = "android.permission.BIND_ACCESSIBILITY_SERVICE" in p
        if (acc && ("android.permission.READ_SMS" in p || "android.permission.RECEIVE_SMS" in p)) findings.add("It wants to read your texts and control the screen: that is how bank codes get stolen")
        if (acc && "android.permission.SYSTEM_ALERT_WINDOW" in p) findings.add("It wants to draw over other apps and control the screen: a fake screen can sit over your bank app")
        if ("android.permission.BIND_VPN_SERVICE" in p && !fromStore) findings.add("It routes your internet through itself and did not come from the store")
        if (acc && !fromStore) findings.add("It asks to control the screen and did not come from the store")
        if ("android.permission.BIND_DEVICE_ADMIN" in p && !fromStore) findings.add("It asks to be a device administrator and did not come from the store")
        if (!fromStore && findings.isEmpty() && p.any { it in INTERESTING }) findings.add("It did not come from the Play Store and asks for powers worth a look")
        val verdict = when { findings.size >= 2 || (findings.isNotEmpty() && acc) -> "danger"; findings.isNotEmpty() -> "warn"; else -> "ok" }
        return Pair(verdict, findings)
    }

    fun onInstalled(ctx: Context, pkg: String) {
        if (!enabled(ctx) || pkg == ctx.packageName) return
        val d = describe(ctx, pkg) ?: return
        thread {
            try {
                val perms = (0 until d.getJSONArray("permissions").length()).map { d.getJSONArray("permissions").getString(it) }
                val fromStore = d.optBoolean("signed_by_store")
                val r = PhoneAlerts.post(ctx, "/api/f/downloads/scan", d)
                val (lv, lf) = localVerdict(perms, fromStore)
                val verdict = r?.optString("verdict")?.ifEmpty { null } ?: lv
                val findings = JSONArray()
                r?.optJSONArray("findings")?.let { for (i in 0 until it.length()) { val f = it.optJSONObject(i); if (f == null || f.optInt("weight", 1) > 0) findings.put(it.opt(i)) } }
                if (findings.length() == 0) for (f in lf) findings.put(f)
                if (verdict == "ok" || verdict == "safe" || verdict == "clean") return@thread          // nothing to bother the person with
                val card = JSONObject().put("id", r?.opt("id")).put("package", pkg).put("label", d.optString("label")).put("verdict", verdict)
                    .put("advice", r?.optString("advice") ?: "").put("findings", findings).put("permissions", d.getJSONArray("interesting"))
                    .put("installer", d.optString("installer")).put("signed_by_store", fromStore).put("at", System.currentTimeMillis())
                queue(ctx, card)
                PhoneAlerts.notify(ctx, ("inst$pkg").hashCode(), if (verdict == "danger") "The app you just installed looks dangerous" else "About the app you just installed",
                    "\"${d.optString("label")}\" ${if (fromStore) "" else "did not come from the Play Store and "}asks for powers scam apps use. Tap to decide: keep it or delete it.",
                    extras = mapOf(PhoneAlerts.EXTRA_INSTALL_CARD to card.toString()))
            } catch (_: Throwable) { }
        }
    }

    private fun queue(ctx: Context, card: JSONObject) {
        val p = prefs(ctx)
        synchronized(this) {
            val q = JSONArray(p.getString("queue", "[]"))
            q.put(card)
            p.edit().putString("queue", q.toString()).apply()
        }
    }

    fun drain(ctx: Context): String {
        val p = prefs(ctx)
        synchronized(this) {
            val s = p.getString("queue", "[]") ?: "[]"
            p.edit().putString("queue", "[]").apply()
            return s
        }
    }

    /** Android's own uninstall confirmation for [pkg]; the person decides there. */
    fun uninstall(ctx: Context, pkg: String) {
        if (pkg.isEmpty()) return
        try {
            ctx.startActivity(Intent(Intent.ACTION_DELETE, Uri.parse("package:$pkg")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        } catch (_: Exception) { appInfo(ctx, pkg) }
    }

    fun appInfo(ctx: Context, pkg: String) {
        if (pkg.isEmpty()) return
        try { ctx.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$pkg")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) } catch (_: Exception) { }
    }
}
