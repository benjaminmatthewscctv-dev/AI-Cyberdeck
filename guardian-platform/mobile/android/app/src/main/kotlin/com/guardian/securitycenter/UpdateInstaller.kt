package com.guardian.securitycenter

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import io.flutter.plugin.common.MethodChannel
import java.io.File

/**
 * Hands a downloaded APK to Android's package installer. Android shows its own confirmation and, the
 * first time, asks the person to allow installs from this app. Nothing installs silently, and the file
 * must live in the app's own cache (see res/xml/file_paths.xml).
 */
object UpdateInstaller {
    fun register(ctx: Context, ch: MethodChannel) {
        ch.setMethodCallHandler { call, result ->
            when (call.method) {
                "abi" -> result.success(Build.SUPPORTED_ABIS.firstOrNull() ?: "arm64-v8a")
                "canInstall" -> result.success(ctx.packageManager.canRequestPackageInstalls())
                "openInstallSettings" -> {
                    ctx.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${ctx.packageName}"))
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                    result.success(null)
                }
                "install" -> {
                    val path = call.argument<String>("path")
                    val file = if (path != null) File(path) else null
                    if (file == null || !file.exists() || !file.canonicalPath.startsWith(ctx.cacheDir.canonicalPath)) {
                        result.error("bad_path", "update file is not in the app cache", null); return@setMethodCallHandler
                    }
                    // the file must really be the app it was downloaded as: a release filed under the wrong app on
                    // the node (or anything else in that file) is refused before Android's installer ever sees it
                    val expected = call.argument<String>("package") ?: ctx.packageName
                    val actual = AppLinks.apkPackage(ctx, file.absolutePath)
                    if ((expected != AppLinks.SECURITY && expected != AppLinks.MONEY) || actual != expected) {
                        try { file.delete() } catch (_: Exception) { }
                        result.error("wrong_app", "That download is not the app it should be, so it was not installed.", null); return@setMethodCallHandler
                    }
                    val uri = FileProvider.getUriForFile(ctx, "${ctx.packageName}.fileprovider", file)
                    ctx.startActivity(Intent(Intent.ACTION_VIEW)
                        .setDataAndType(uri, "application/vnd.android.package-archive")
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION))
                    result.success(null)
                }
                else -> result.notImplemented()
            }
        }
    }
}
