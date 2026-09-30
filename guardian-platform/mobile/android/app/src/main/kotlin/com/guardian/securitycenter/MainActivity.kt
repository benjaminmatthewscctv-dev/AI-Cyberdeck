package com.guardian.securitycenter

import android.app.role.RoleManager
import android.content.Intent
import android.os.Build
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel

class MainActivity : FlutterActivity() {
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
