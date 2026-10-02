package com.guardian.securitycenter

import android.app.role.RoleManager
import android.content.Intent
import android.os.Build
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel

class MainActivity : FlutterActivity() {
    private var calls: MethodChannel? = null
    private var launchedFor: String? = null
    private var watch: MethodChannel? = null
    private var launchMessage: String? = null
    private var launchShared: String? = null

    override fun configureFlutterEngine(engine: FlutterEngine) {
        super.configureFlutterEngine(engine)
        UpdateInstaller.register(this, MethodChannel(engine.dartExecutor.binaryMessenger, "securitycenter/update"))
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
                    result.success(mapOf("message" to launchMessage, "shared" to launchShared))
                    launchMessage = null; launchShared = null
                }
                else -> result.notImplemented()
            }
        }
    }

    private fun sharedText(i: Intent?): String? =
        if (i?.action == Intent.ACTION_SEND && i.type == "text/plain") i.getStringExtra(Intent.EXTRA_TEXT)?.take(4000) else null

    /** A notification tap or a share while the app is already running. */
    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        intent.getStringExtra(SuspectCalls.EXTRA_ID)?.let { calls?.invokeMethod("open", it) }
        intent.getStringExtra(FlaggedMessages.EXTRA_ID)?.let { watch?.invokeMethod("message", it) }
        sharedText(intent)?.let { watch?.invokeMethod("shared", it) }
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
