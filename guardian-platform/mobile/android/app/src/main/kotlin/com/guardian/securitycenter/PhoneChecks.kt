package com.guardian.securitycenter

import android.Manifest
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
import android.telephony.SubscriptionManager
import android.telephony.TelephonyManager
import androidx.core.content.ContextCompat
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Part 7 "My exposure" phone tools ("securitycenter/phonechecks"):
 *  - forwarding: asks the carrier "is call forwarding on?" with the read-only USSD query *#21#. Needs CALL_PHONE, which
 *    Flutter asks for only when the person taps "Check call forwarding". The reply text goes back to Flutter as is.
 *  - dial: opens the dialer PRE-FILLED (ACTION_DIAL: the person presses call themselves). Only the codes below are
 *    allowed; nothing destructive is ever offered.
 *  - saveImage: writes a metadata-free photo copy (made in Flutter) to Pictures/Guardian through MediaStore.
 */
object PhoneChecks {
    const val CALL_PHONE_REQUEST = 7421
    /** *#21# check forwarding · ##002# turn every kind of forwarding off (GSM) · *73 turn forwarding off (Verizon). */
    private val DIAL_ALLOWED = setOf("*#21#", "##002#", "*73")

    fun permitted(ctx: Context): Boolean =
        ContextCompat.checkSelfPermission(ctx, Manifest.permission.CALL_PHONE) == PackageManager.PERMISSION_GRANTED

    fun forwarding(ctx: Context, reply: (Map<String, Any?>) -> Unit) {
        if (!permitted(ctx)) { reply(mapOf("ok" to false, "error" to "permission")); return }
        val base = ctx.getSystemService(TelephonyManager::class.java)
        if (base == null) { reply(mapOf("ok" to false, "error" to "unsupported")); return }
        val sub = try { SubscriptionManager.getDefaultVoiceSubscriptionId() } catch (_: Exception) { SubscriptionManager.INVALID_SUBSCRIPTION_ID }
        val tm = if (sub != SubscriptionManager.INVALID_SUBSCRIPTION_ID) (try { base.createForSubscriptionId(sub) } catch (_: Exception) { base }) else base
        val handler = Handler(Looper.getMainLooper())
        val done = AtomicBoolean(false)
        val finish: (Map<String, Any?>) -> Unit = { m -> if (done.compareAndSet(false, true)) reply(m) }
        handler.postDelayed({ finish(mapOf("ok" to false, "error" to "timeout")) }, 25_000)
        try {
            tm.sendUssdRequest("*#21#", object : TelephonyManager.UssdResponseCallback() {
                override fun onReceiveUssdResponse(telephonyManager: TelephonyManager, request: String, response: CharSequence) {
                    finish(mapOf("ok" to true, "reply" to response.toString().take(600)))
                }
                override fun onReceiveUssdResponseFailed(telephonyManager: TelephonyManager, request: String, failureCode: Int) {
                    finish(mapOf("ok" to false, "error" to "failed", "code" to failureCode))
                }
            }, handler)
        } catch (_: SecurityException) {
            finish(mapOf("ok" to false, "error" to "permission"))
        } catch (_: Exception) {
            finish(mapOf("ok" to false, "error" to "unsupported"))
        }
    }

    /** Opens the dialer with [code] typed in. Never places the call. */
    fun dial(ctx: Context, code: String): Boolean {
        if (code !in DIAL_ALLOWED) return false
        return try {
            ctx.startActivity(Intent(Intent.ACTION_DIAL, Uri.fromParts("tel", code, null)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            true
        } catch (_: Exception) { false }
    }

    fun saveImage(ctx: Context, bytes: ByteArray, name: String): Boolean {
        val safe = name.replace(Regex("[^A-Za-z0-9._-]"), "_").take(80).ifEmpty { "clean_photo.jpg" }
        val values = ContentValues().apply {
            put(MediaStore.Images.Media.DISPLAY_NAME, safe)
            put(MediaStore.Images.Media.MIME_TYPE, "image/jpeg")
            put(MediaStore.Images.Media.RELATIVE_PATH, "Pictures/Guardian")
            put(MediaStore.Images.Media.IS_PENDING, 1)
        }
        val resolver = ctx.contentResolver
        val uri = try { resolver.insert(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, values) } catch (_: Exception) { null } ?: return false
        return try {
            resolver.openOutputStream(uri)?.use { it.write(bytes) } ?: throw IllegalStateException("no stream")
            resolver.update(uri, ContentValues().apply { put(MediaStore.Images.Media.IS_PENDING, 0) }, null, null)
            true
        } catch (_: Exception) {
            try { resolver.delete(uri, null, null) } catch (_: Exception) { }
            false
        }
    }
}
