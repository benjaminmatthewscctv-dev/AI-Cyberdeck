package com.guardian.securitycenter

import io.flutter.plugin.common.MethodChannel
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlin.coroutines.resume

/** Single method channel shared by the Flutter side and the screening service. */
object CallerBridge {
    @Volatile var channel: MethodChannel? = null

    suspend fun ask(number: String): Map<String, String>? = suspendCancellableCoroutine { cont ->
        val ch = channel ?: run { cont.resume(null); return@suspendCancellableCoroutine }
        android.os.Handler(android.os.Looper.getMainLooper()).post {
            ch.invokeMethod("incoming", number, object : MethodChannel.Result {
                @Suppress("UNCHECKED_CAST")
                override fun success(r: Any?) { cont.resume(r as? Map<String, String>) }
                override fun error(c: String, m: String?, d: Any?) { cont.resume(null) }
                override fun notImplemented() { cont.resume(null) }
            })
        }
    }
}
