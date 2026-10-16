package com.guardian.securitycenter

import android.os.Build
import android.telecom.Call
import android.telecom.CallScreeningService
import android.telecom.CallScreeningService.CallResponse
import android.telecom.Connection
import kotlinx.coroutines.*
import java.security.MessageDigest

/**
 * Android hands every incoming call here before it rings (once the user grants
 * the call-screening role). We answer from an on-device cache first, then ask
 * Flutter (which asks the server) with a hard 900 ms budget. Unknown = allow.
 */
class ScreeningService : CallScreeningService() {
    private val scope = CoroutineScope(Dispatchers.Default + SupervisorJob())

    override fun onScreenCall(details: Call.Details) {
        if (details.callDirection != Call.Details.DIRECTION_INCOMING) { respond(details, allow()); return }
        val number = details.handle?.schemeSpecificPart ?: run { respond(details, allow()); return }
        val verification = verification(details)
        val cached = LocalCache.category(this, number)
        if (cached != null) {
            respond(details, decide(cached))
            SuspectCalls.record(this, number, cached, cached, "Marked on this phone", verification)
            return
        }
        scope.launch {
            val verdict = withTimeoutOrNull(900) { CallerBridge.ask(number) }
            val action = verdict?.get("action") ?: "allow"
            respond(details, decide(action))
            // Every call reaching a screening app is from a number not in the contacts; record the suspect ones
            // for the Calls list and offer "Transcribe" (see SuspectCalls). Never blocks the answer above.
            // A number the network could not verify (STIR/SHAKEN) is worth the list even when nothing else is known.
            val reason = verdict?.get("label").orEmpty().ifEmpty { if (verification == "failed" || verification == "not_verified") "The phone network could not verify this number" else "" }
            SuspectCalls.record(this@ScreeningService, number, action, verdict?.get("category"), reason, verification)
        }
    }

    /**
     * Part 3 #8: what the carrier network said about the caller's number (Android 11+). "failed" = the number was
     * signed as someone else's (spoofed); "not_verified" = no attestation reached this phone; "verified" = passed.
     */
    private fun verification(d: Call.Details): String {
        if (Build.VERSION.SDK_INT < 30) return ""
        return try {
            when (d.callerNumberVerificationStatus) {
                Connection.VERIFICATION_STATUS_PASSED -> "verified"
                Connection.VERIFICATION_STATUS_FAILED -> "failed"
                Connection.VERIFICATION_STATUS_NOT_VERIFIED -> "not_verified"
                else -> ""
            }
        } catch (_: Throwable) { "" }
    }

    private fun decide(action: String): CallResponse = when (action) {
        "reject" -> CallResponse.Builder().setDisallowCall(true).setRejectCall(true).setSkipNotification(false).build()
        "silence" -> CallResponse.Builder().setSilenceCall(true).build()
        else -> allow()
    }

    private fun allow() = CallResponse.Builder().build()
    private fun respond(d: Call.Details, r: CallResponse) = respondToCall(d, r)
    override fun onDestroy() { scope.cancel(); super.onDestroy() }
}

/** Tiny on-device cache of numbers the user or the service has marked. */
object LocalCache {
    private const val PREFS = "sc_callers"
    fun category(ctx: android.content.Context, number: String): String? =
        ctx.getSharedPreferences(PREFS, 0).getString(key(number), null)
    fun mark(ctx: android.content.Context, number: String, category: String) =
        ctx.getSharedPreferences(PREFS, 0).edit().putString(key(number), category).apply()
    fun all(ctx: android.content.Context): List<String> = ctx.getSharedPreferences(PREFS, 0).all.keys.toList()
    private fun key(n: String): String {
        val digits = n.filter { it.isDigit() }.let { if (it.length == 10) "1$it" else it }
        return MessageDigest.getInstance("SHA-256").digest(digits.toByteArray()).joinToString("") { "%02x".format(it) }
    }
}
