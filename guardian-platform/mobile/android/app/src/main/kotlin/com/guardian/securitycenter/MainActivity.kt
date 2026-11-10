package com.guardian.securitycenter

import android.app.role.RoleManager
import android.content.Intent
import android.net.Uri
import android.net.VpnService
import android.os.Build
import java.io.File
import io.flutter.embedding.android.FlutterFragmentActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel

/** A FragmentActivity so local_auth can show the fingerprint / face prompt (Guardian 2 approvals). */
class MainActivity : FlutterFragmentActivity() {
    private var calls: MethodChannel? = null
    private var launchedFor: String? = null
    private var watch: MethodChannel? = null
    private var launchMessage: String? = null
    private var launchShared: String? = null
    private var launchImage: String? = null
    private var launchAudio: String? = null
    private var launchKidCard: Boolean = false
    private var launchKidCardKind: String = "purchase"
    private var launchKidCardJson: String? = null
    private var launchInstallCard: String? = null
    private var purchases: MethodChannel? = null
    private var launchApprove: String? = null
    private var pendingVpn: MethodChannel.Result? = null
    private var identity: MethodChannel? = null
    private var launchEmail: String? = null
    private var launchVerify: String? = null
    private var launchContact: List<String>? = null
    private var pendingCallPermission: MethodChannel.Result? = null
    // build 17: Security Center and Guardian Money (AppLinks.kt)
    private var apps: MethodChannel? = null
    private var launchRoute: String? = null
    private var pendingLink: MethodChannel.Result? = null

    override fun configureFlutterEngine(engine: FlutterEngine) {
        super.configureFlutterEngine(engine)
        UpdateInstaller.register(this, MethodChannel(engine.dartExecutor.binaryMessenger, "securitycenter/update"))
        // build 17: which app this is, the other app (installed? open it at a route), and Guardian Money's link handoff
        val ac = MethodChannel(engine.dartExecutor.binaryMessenger, "guardian/apps")
        apps = ac
        launchRoute = AppLinks.takeRoute(this)          // handed over by the other app through RouteActivity, taken once
        ac.setMethodCallHandler { call, result ->
            when (call.method) {
                "which" -> result.success(if (AppLinks.isMoney(this)) "money" else "security")
                "installed" -> result.success(AppLinks.installed(this, call.argument<String>("pkg") ?: AppLinks.other(this)))
                "open" -> result.success(AppLinks.open(this, call.argument<String>("pkg") ?: AppLinks.other(this), call.argument<String>("route")))
                "launchRoute" -> { result.success(launchRoute ?: AppLinks.takeRoute(this)); launchRoute = null }
                // who posts purchase notifications (AppLinks.moneyReady / reportReady)
                "moneyReady" -> result.success(AppLinks.moneyReady(this))
                "reportReady" -> { AppLinks.reportReady(this, call.argument<Boolean>("ready") ?: false); result.success(null) }
                "linkFromSecurity" -> {
                    if (!AppLinks.isMoney(this)) result.success(mapOf("ok" to false, "error" to "not_money"))
                    else if (pendingLink != null) result.success(mapOf("ok" to false, "error" to "busy"))
                    else {
                        pendingLink = result
                        val err = AppLinks.requestLink(this)
                        if (err != null) { pendingLink = null; result.success(mapOf("ok" to false, "error" to err)) }
                    }
                }
                else -> result.notImplemented()
            }
        }
        val ch = MethodChannel(engine.dartExecutor.binaryMessenger, "securitycenter/callerid")
        CallerBridge.channel = ch
        ch.setMethodCallHandler { call, result ->
            when (call.method) {
                "isEnabled" -> result.success(hasRole())
                "requestRole" -> { requestRole(); result.success(null) }
                "mark" -> {
                    val n = call.argument<String>("number")!!; val c = call.argument<String>("category")!!
                    LocalCache.mark(this, n, c); result.success(null)
                }
                "flaggedNumbers" -> result.success(LocalCache.all(this))
                "reload" -> result.success(null)      // Android reads the cache live; nothing to reload
                else -> result.notImplemented()
            }
        }
        // Suspect calls: the screening service queues them; Flutter keeps the list, durations and transcripts.
        val sc = MethodChannel(engine.dartExecutor.binaryMessenger, "securitycenter/calls")
        calls = sc
        launchedFor = intent?.getStringExtra(SuspectCalls.EXTRA_ID)
        sc.setMethodCallHandler { call, result ->
            when (call.method) {
                "drain" -> result.success(SuspectCalls.drain(this))
                "launchedFor" -> { result.success(launchedFor); launchedFor = null }
                "unknownIsSuspect" -> result.success(SuspectCalls.unknownIsSuspect(this))
                "setUnknownIsSuspect" -> { SuspectCalls.setUnknownIsSuspect(this, call.argument<Boolean>("on") ?: true); result.success(null) }
                "trust" -> { SuspectCalls.trust(this, call.argument<String>("number") ?: ""); result.success(null) }
                "duration" -> result.success(SuspectCalls.callLogDuration(this, call.argument<String>("number") ?: "",
                    (call.argument<Number>("at") ?: 0).toLong()))
                else -> result.notImplemented()
            }
        }

        // Connected apps: flagged messages from the notification listener, and text shared in from other apps.
        val wc = MethodChannel(engine.dartExecutor.binaryMessenger, "securitycenter/watch")
        watch = wc
        launchMessage = intent?.getStringExtra(FlaggedMessages.EXTRA_ID)
        launchShared = sharedText(intent)
        launchImage = sharedImage(intent)
        launchAudio = sharedAudio(intent)
        launchKidCard = intent?.getBooleanExtra(PhoneAlerts.EXTRA_KID_CARD, false) == true
        launchKidCardKind = intent?.getStringExtra(PhoneAlerts.EXTRA_KID_CARD_KIND) ?: "purchase"
        launchKidCardJson = intent?.getStringExtra(PhoneAlerts.EXTRA_KID_CARD_JSON)
        launchInstallCard = intent?.getStringExtra(PhoneAlerts.EXTRA_INSTALL_CARD)
        // Guardian 2: L2/L3 purchase notifications (PurchaseAlerts.kt). Approve opens the app for the fingerprint check;
        // decline is handled by PurchaseActionReceiver straight from the notification.
        val pc = MethodChannel(engine.dartExecutor.binaryMessenger, "securitycenter/purchases")
        purchases = pc
        launchApprove = intent?.getStringExtra(PurchaseAlerts.EXTRA_APPROVE)
        pc.setMethodCallHandler { call, result ->
            when (call.method) {
                "notify" -> result.success(PurchaseAlerts.notifyOnce(this, call.argument<String>("id") ?: "", (call.argument<Number>("level") ?: 0).toInt(),
                    call.argument<String>("title") ?: "A purchase is waiting", call.argument<String>("text") ?: ""))
                "cancel" -> { PurchaseAlerts.cancel(this, call.argument<String>("id") ?: ""); result.success(null) }
                "startWatch" -> { try { PurchaseWatch.schedule(this) } catch (_: Throwable) { }; result.success(null) }
                "stopWatch" -> { PurchaseAlerts.stop(this); result.success(null) }
                "withdraw" -> { PurchaseAlerts.withdraw(this); result.success(null) }
                "launch" -> { result.success(launchApprove); launchApprove = null }
                else -> result.notImplemented()
            }
        }
        // Part 6: Home protection when away (HomeTunnel.kt). Keys and the tunnel live on this side; Flutter only sees status.
        MethodChannel(engine.dartExecutor.binaryMessenger, "securitycenter/tunnel").setMethodCallHandler { call, result ->
            val reply: (Any?) -> Unit = { result.success(it) }
            when (call.method) {
                "status" -> HomeTunnel.async({ HomeTunnel.status(this) }, reply)
                "enroll" -> HomeTunnel.async({ HomeTunnel.enroll(this, call.argument<String>("name")) }, reply)
                "enable" -> {
                    // Android's own "Connection request" for a VPN, once; the answer arrives in onActivityResult
                    val consent = try { VpnService.prepare(this) } catch (_: Exception) { null }
                    if (consent == null) enableTunnel(result)
                    else if (pendingVpn != null) result.success(mapOf("ok" to false, "error" to "busy"))
                    else { pendingVpn = result; try { startActivityForResult(consent, HomeTunnel.VPN_REQUEST) } catch (_: Exception) { pendingVpn = null; result.success(mapOf("ok" to false, "error" to "consent")) } }
                }
                "disable" -> HomeTunnel.async({ HomeTunnel.setEnabled(this, false); HomeTunnel.status(this) }, reply)
                "setAuto" -> HomeTunnel.async({ HomeTunnel.setAuto(this, call.argument<Boolean>("on") ?: true); HomeTunnel.status(this) }, reply)
                "setHomeOff" -> HomeTunnel.async({ HomeTunnel.setHomeOff(this, call.argument<Boolean>("on") ?: false); HomeTunnel.status(this) }, reply)
                "setDirect" -> HomeTunnel.async({ HomeTunnel.setDirect(this, call.argument<Boolean>("on") ?: true); HomeTunnel.status(this) }, reply)
                "serverInfo" -> HomeTunnel.async({ HomeTunnel.serverInfo(this, call.argument<String>("local_endpoint"), call.argument<Boolean>("lan_ok")); null }, reply)
                "forget" -> HomeTunnel.async({ HomeTunnel.forget(this); mapOf("ok" to true) }, reply)
                "openVpnSettings" -> { try { startActivity(Intent(android.provider.Settings.ACTION_VPN_SETTINGS)) } catch (_: Exception) { }; result.success(null) }
                else -> result.notImplemented()
            }
        }
        // Part 7: My exposure phone tools (PhoneChecks.kt). CALL_PHONE is asked for only when "Check call forwarding" is tapped.
        MethodChannel(engine.dartExecutor.binaryMessenger, "securitycenter/phonechecks").setMethodCallHandler { call, result ->
            when (call.method) {
                "permitted" -> result.success(PhoneChecks.permitted(this))
                "requestCallPermission" -> {
                    if (PhoneChecks.permitted(this)) result.success(true)
                    else if (pendingCallPermission != null) result.success(false)
                    else {
                        pendingCallPermission = result
                        try { androidx.core.app.ActivityCompat.requestPermissions(this, arrayOf(android.Manifest.permission.CALL_PHONE), PhoneChecks.CALL_PHONE_REQUEST) }
                        catch (_: Exception) { pendingCallPermission = null; result.success(false) }
                    }
                }
                "forwarding" -> PhoneChecks.forwarding(this) { result.success(it) }
                "dial" -> result.success(PhoneChecks.dial(this, call.argument<String>("code") ?: ""))
                "saveImage" -> {
                    val bytes = call.argument<ByteArray>("bytes")
                    val name = call.argument<String>("name") ?: "clean_photo.jpg"
                    if (bytes == null) result.success(false)
                    else Thread { val ok = PhoneChecks.saveImage(this, bytes, name); runOnUiThread { result.success(ok) } }.start()
                }
                else -> result.notImplemented()
            }
        }
        // Part 8: Identity Shield. "Is it really you?" signs with a Keystore key behind BiometricPrompt (PresenceKey.kt);
        // the verify-contact question on the claimed person's phone, and an .eml shared in (IdentityAlerts.kt).
        MethodChannel(engine.dartExecutor.binaryMessenger, "securitycenter/presence").setMethodCallHandler { call, result ->
            when (call.method) {
                "status" -> result.success(PresenceKey.status(this))
                "enroll" -> Thread { val r = try { PresenceKey.enroll(this) } catch (_: Throwable) { mapOf("ok" to false, "error" to "keystore") }; runOnUiThread { result.success(r) } }.start()
                "sign" -> PresenceKey.sign(this, call.argument<String>("payload") ?: "", call.argument<String>("title") ?: "Is it really you?",
                    call.argument<String>("subtitle") ?: "") { result.success(it) }
                "reset" -> { PresenceKey.reset(); result.success(null) }
                else -> result.notImplemented()
            }
        }
        val ic = MethodChannel(engine.dartExecutor.binaryMessenger, "securitycenter/identity")
        identity = ic
        launchEmail = IdentityAlerts.sharedEmail(this, intent)
        launchVerify = intent?.getStringExtra(IdentityAlerts.EXTRA_VERIFY_JSON)
        launchContact = IdentityAlerts.sharedContactNumbers(this, intent)
        ic.setMethodCallHandler { call, result ->
            when (call.method) {
                "launch" -> { result.success(mapOf("sharedEmail" to launchEmail, "verify" to launchVerify, "sharedContact" to launchContact)); launchEmail = null; launchVerify = null; launchContact = null }
                "notifyVerify" -> result.success(IdentityAlerts.notifyOnce(this, call.argument<String>("id") ?: "", call.argument<String>("from") ?: "",
                    call.argument<String>("channel") ?: ""))
                "cancelVerify" -> { IdentityAlerts.cancel(this, call.argument<String>("id") ?: ""); result.success(null) }
                "startWatch" -> { try { IdentityWatch.schedule(this) } catch (_: Throwable) { }; result.success(null) }
                else -> result.notImplemented()
            }
        }
        if (!AppLinks.isMoney(this)) {                          // Guardian Money runs none of the phone protections
            if (HomeTunnel.enabled(this)) HomeTunnelWatch.start(this)   // the watcher may have been stopped by the system
            SimCanary.start(this)                                   // no-op until the person turns SIM swap alerts on
            CryptoAtm.start(this)                                   // no-op until "Warn me near crypto ATMs" is on
            InstallGuard.register(this)                             // PACKAGE_ADDED needs a runtime receiver on Android 8+
        }
        wc.setMethodCallHandler { call, result ->
            when (call.method) {
                "enabled" -> result.success(MessageWatch.enabled(this))
                "openSettings" -> { startActivity(Intent(android.provider.Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)); result.success(null) }
                "apps" -> result.success(WatchedApps.list(this))
                "setApp" -> { WatchedApps.set(this, call.argument<String>("pkg") ?: "", call.argument<Boolean>("on") ?: true); result.success(null) }
                "drain" -> result.success(FlaggedMessages.drain(this))
                "riskyApps" -> result.success(WatchedApps.risky(this))
                "setMuted" -> { WatchedApps.setMuted(this, (call.arguments as? List<*>)?.map { it.toString() } ?: emptyList()); result.success(null) }
                "launch" -> {
                    result.success(mapOf("message" to launchMessage, "shared" to launchShared, "sharedImage" to launchImage, "sharedAudio" to launchAudio,
                        "kidCard" to launchKidCard, "kidCardKind" to launchKidCardKind, "kidCardJson" to launchKidCardJson, "installCard" to launchInstallCard))
                    launchMessage = null; launchShared = null; launchImage = null; launchAudio = null; launchKidCard = false; launchKidCardKind = "purchase"; launchKidCardJson = null; launchInstallCard = null
                }
                // area 3: SIM swap alerts (Settings toggle; Flutter asks for READ_PHONE_STATE first)
                "simWatchStatus" -> result.success(mapOf("on" to SimCanary.enabled(this), "permitted" to SimCanary.permitted(this)))
                "simWatch" -> { SimCanary.setEnabled(this, call.argument<Boolean>("on") ?: false); result.success(null) }
                // area 5: mirror of the child-phone profile for the notification listener
                "setChild" -> { KidsMode.set(this, call.argument<Boolean>("on") ?: false, (call.argument<Number>("limit") ?: 20).toDouble()); result.success(null) }
                // area 4: compare enabled accessibility services with the baseline now
                "accessibilityCheck" -> { AccessibilityWatch.check(this); result.success(null) }
                // Part 3 #3: "Warn me near crypto ATMs" (Flutter asks for coarse location first)
                "atmWatchStatus" -> result.success(mapOf("on" to CryptoAtm.enabled(this), "permitted" to CryptoAtm.permitted(this)))
                "atmWatch" -> { CryptoAtm.setEnabled(this, call.argument<Boolean>("on") ?: false); result.success(null) }
                // Part 3 #1: the node's money templates, cached for MessageWatch
                "setMoneyTemplates" -> { MoneyWatch.setTemplates(this, call.argument<String>("json") ?: ""); result.success(null) }
                // Part 3 #25: the parent's consent and the node's pattern list, mirrored for the listener
                "setKidPatterns" -> { KidPatterns.set(this, call.argument<Boolean>("on") ?: false, call.argument<String>("patterns") ?: ""); result.success(null) }
                // Part 3 #11: the app-install guard
                "installGuard" -> result.success(InstallGuard.enabled(this))
                "setInstallGuard" -> { InstallGuard.setEnabled(this, call.argument<Boolean>("on") ?: true); result.success(null) }
                "drainInstalls" -> result.success(InstallGuard.drain(this))
                "uninstall" -> { InstallGuard.uninstall(this, call.argument<String>("pkg") ?: ""); result.success(null) }
                "appInfo" -> { InstallGuard.appInfo(this, call.argument<String>("pkg") ?: ""); result.success(null) }
                // Part 3 #9: play a shared voicemail through the loudspeaker for listen-along
                "playAudio" -> result.success(VoicemailPlayer.play(this, call.argument<String>("path") ?: ""))
                "stopAudio" -> { VoicemailPlayer.stop(); result.success(null) }
                else -> result.notImplemented()
            }
        }
    }

    /** A scammer's "allow accessibility" is usually granted while the app is in the background: look on every return. */
    override fun onResume() {
        super.onResume()
        if (!AppLinks.isMoney(this)) try { AccessibilityWatch.check(this); SimCanary.start(this); CryptoAtm.check(this) } catch (_: Throwable) { }
    }

    private fun enableTunnel(result: MethodChannel.Result) =
        HomeTunnel.async({ HomeTunnel.setEnabled(this, true); HomeTunnel.evaluate(this); HomeTunnel.status(this) + mapOf("ok" to true) }, { result.success(it) })

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        if (requestCode == PhoneChecks.CALL_PHONE_REQUEST) {
            val r = pendingCallPermission; pendingCallPermission = null
            r?.success(grantResults.isNotEmpty() && grantResults[0] == android.content.pm.PackageManager.PERMISSION_GRANTED)
            return
        }
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
    }

    @Deprecated("FlutterFragmentActivity still delivers results here")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode == HomeTunnel.VPN_REQUEST) {
            val r = pendingVpn; pendingVpn = null
            if (r == null) return
            if (resultCode == RESULT_OK) enableTunnel(r) else r.success(mapOf("ok" to false, "error" to "consent"))
            return
        }
        if (requestCode == AppLinks.LINK_REQUEST) {
            val r = pendingLink; pendingLink = null
            r?.success(AppLinks.linkFromResult(resultCode, data))
            return
        }
        @Suppress("DEPRECATION")
        super.onActivityResult(requestCode, resultCode, data)
    }

    override fun onDestroy() { try { InstallGuard.unregister(this); VoicemailPlayer.stop() } catch (_: Throwable) { }; super.onDestroy() }

    private fun sharedText(i: Intent?): String? = when {
        i?.action == Intent.ACTION_SEND && i.type == "text/plain" -> i.getStringExtra(Intent.EXTRA_TEXT)?.take(4000)
        i?.action == Intent.ACTION_VIEW && i.data != null -> i.data.toString().take(4000)
        else -> null
    }

    /** A picture shared in ("Share" → Security Center): copied into this app's cache so Flutter can read it after the grant lapses. */
    private fun sharedImage(i: Intent?): String? = sharedFile(i, "image/", "img", 12L * 1024 * 1024)   // the phone shrinks it, but not a 40 MB RAW

    /** Part 3 #9: a voicemail recording shared in, copied the same way for VoicemailPlayer. */
    private fun sharedAudio(i: Intent?): String? = sharedFile(i, "audio/", "audio", 40L * 1024 * 1024)

    private fun sharedFile(i: Intent?, mime: String, ext: String, maxBytes: Long): String? {
        if (i?.action != Intent.ACTION_SEND || i.type?.startsWith(mime) != true) return null
        @Suppress("DEPRECATION")
        val uri = (if (Build.VERSION.SDK_INT >= 33) i.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java) else i.getParcelableExtra(Intent.EXTRA_STREAM)) ?: return null
        return try {
            val dir = File(cacheDir, "shared").apply { mkdirs() }
            dir.listFiles()?.filter { System.currentTimeMillis() - it.lastModified() > 3600_000 }?.forEach { it.delete() }
            val out = File(dir, "shared_${System.currentTimeMillis()}.$ext")
            contentResolver.openInputStream(uri)?.use { input -> out.outputStream().use { o -> input.copyTo(o) } } ?: return null
            if (out.length() > maxBytes) { out.delete(); return null }
            out.absolutePath
        } catch (_: Exception) { null }
    }

    /** A notification tap or a share while the app is already running. */
    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        intent.getStringExtra(SuspectCalls.EXTRA_ID)?.let { calls?.invokeMethod("open", it) }
        intent.getStringExtra(FlaggedMessages.EXTRA_ID)?.let { watch?.invokeMethod("message", it) }
        sharedText(intent)?.let { watch?.invokeMethod("shared", it) }
        sharedImage(intent)?.let { watch?.invokeMethod("sharedImage", it) }
        sharedAudio(intent)?.let { watch?.invokeMethod("sharedAudio", it) }
        if (intent.getBooleanExtra(PhoneAlerts.EXTRA_KID_CARD, false)) watch?.invokeMethod("kidCard",
            mapOf("kind" to (intent.getStringExtra(PhoneAlerts.EXTRA_KID_CARD_KIND) ?: "purchase"), "card" to intent.getStringExtra(PhoneAlerts.EXTRA_KID_CARD_JSON)))
        intent.getStringExtra(PhoneAlerts.EXTRA_INSTALL_CARD)?.let { watch?.invokeMethod("installCard", it) }
        intent.getStringExtra(PurchaseAlerts.EXTRA_APPROVE)?.let { purchases?.invokeMethod("approve", it) }
        IdentityAlerts.sharedEmail(this, intent)?.let { identity?.invokeMethod("sharedEmail", it) }
        intent.getStringExtra(IdentityAlerts.EXTRA_VERIFY_JSON)?.let { identity?.invokeMethod("verify", it) }
        IdentityAlerts.sharedContactNumbers(this, intent)?.let { identity?.invokeMethod("sharedContact", it) }
        AppLinks.takeRoute(this)?.let { apps?.invokeMethod("route", it) }
    }

    private fun hasRole(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return false
        val rm = getSystemService(RoleManager::class.java)
        return rm.isRoleHeld(RoleManager.ROLE_CALL_SCREENING)
    }

    private fun requestRole() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return
        val rm = getSystemService(RoleManager::class.java)
        if (!rm.isRoleHeld(RoleManager.ROLE_CALL_SCREENING))
            startActivityForResult(rm.createRequestRoleIntent(RoleManager.ROLE_CALL_SCREENING), 4401)
    }
}
