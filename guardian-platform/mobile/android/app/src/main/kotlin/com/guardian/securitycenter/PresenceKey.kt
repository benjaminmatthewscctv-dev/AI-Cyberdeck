package com.guardian.securitycenter

import android.content.Context
import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyPermanentlyInvalidatedException
import android.security.keystore.KeyProperties
import android.security.keystore.StrongBoxUnavailableException
import android.util.Base64
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricManager.Authenticators.BIOMETRIC_STRONG
import androidx.biometric.BiometricManager.Authenticators.DEVICE_CREDENTIAL
import androidx.biometric.BiometricPrompt
import androidx.core.content.ContextCompat
import androidx.fragment.app.FragmentActivity
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.MessageDigest
import java.security.PrivateKey
import java.security.Signature
import java.security.spec.ECGenParameterSpec

/**
 * Part 8 (CONTRACT-PART8.md, Module D) - "is it really you?" for identity-sensitive actions.
 *
 * One hardware-backed EC P-256 key per phone in the Android Keystore (StrongBox when the phone has one). The private key
 * never leaves the secure hardware and can only be used right after the person proves it is them:
 * setUserAuthenticationRequired(true) with a per-use authentication (timeout 0), so every signature needs its own
 * fingerprint / face / screen-lock prompt. The prompt is BiometricPrompt with a CryptoObject wrapping the Signature,
 * so the Keystore itself checks that THIS authentication unlocked THIS signature (a hooked "success" callback cannot sign).
 *
 *  - Android 11+ (API 30): strong biometric OR the screen-lock PIN/pattern/password, every use.
 *  - Android 10 (API 29): strong biometric only (the platform cannot bind a device credential to a crypto operation there).
 *  - A new fingerprint enrolled on the phone invalidates the key (KeyPermanentlyInvalidatedException); Flutter re-enrols.
 *
 * Flutter talks to this through the "securitycenter/presence" channel (lib/g2/presence.dart): status, enroll, sign, reset.
 * The node sends a nonce; the phone signs "nonce|action|device" and gets back a single-use presence token.
 */
object PresenceKey {
    private const val ALIAS = "guardian_presence_v1"
    private const val KEYSTORE = "AndroidKeyStore"

    private fun keyStore(): KeyStore = KeyStore.getInstance(KEYSTORE).apply { load(null) }

    private fun allowed(): Int = if (Build.VERSION.SDK_INT >= 30) BIOMETRIC_STRONG or DEVICE_CREDENTIAL else BIOMETRIC_STRONG

    /** What BiometricManager says about the authenticators the key needs: ok | none_enrolled | no_hardware | unavailable | update | unsupported. */
    fun canAuthenticate(ctx: Context): String = when (BiometricManager.from(ctx).canAuthenticate(allowed())) {
        BiometricManager.BIOMETRIC_SUCCESS -> "ok"
        BiometricManager.BIOMETRIC_ERROR_NONE_ENROLLED -> "none_enrolled"
        BiometricManager.BIOMETRIC_ERROR_NO_HARDWARE -> "no_hardware"
        BiometricManager.BIOMETRIC_ERROR_HW_UNAVAILABLE -> "unavailable"
        BiometricManager.BIOMETRIC_ERROR_SECURITY_UPDATE_REQUIRED -> "update"
        else -> "unsupported"
    }

    fun enrolled(): Boolean = try { keyStore().containsAlias(ALIAS) } catch (_: Exception) { false }

    fun status(ctx: Context): Map<String, Any?> = mapOf(
        "enrolled" to enrolled(),
        "can" to canAuthenticate(ctx),
        "credential_ok" to (Build.VERSION.SDK_INT >= 30),        // screen-lock PIN accepted as well as biometrics
        "public_key_spki_b64" to publicKey(),
        "sdk" to Build.VERSION.SDK_INT,
    )

    private fun publicKey(): String? = try {
        keyStore().getCertificate(ALIAS)?.publicKey?.encoded?.let { Base64.encodeToString(it, Base64.NO_WRAP) }
    } catch (_: Exception) { null }

    fun reset() { try { keyStore().deleteEntry(ALIAS) } catch (_: Exception) { } }

    private fun spec(strongBox: Boolean, attest: Boolean): KeyGenParameterSpec {
        val b = KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_SIGN)
            .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
            .setDigests(KeyProperties.DIGEST_SHA256)
            .setUserAuthenticationRequired(true)
            .setInvalidatedByBiometricEnrollment(true)
        if (Build.VERSION.SDK_INT >= 30) b.setUserAuthenticationParameters(0, KeyProperties.AUTH_BIOMETRIC_STRONG or KeyProperties.AUTH_DEVICE_CREDENTIAL)
        // API 29: the default (no validity duration) already means "a biometric for every use"
        if (attest) b.setAttestationChallenge(MessageDigest.getInstance("SHA-256").digest("guardian-presence-enrol".toByteArray()))
        if (strongBox) b.setIsStrongBoxBacked(true)
        return b.build()
    }

    /**
     * Make the key (replacing any old one) and return {ok, public_key_spki_b64, attestation_chain, strongbox} or {ok:false, error}.
     * StrongBox and attestation are tried first and dropped on phones that refuse them.
     */
    fun enroll(ctx: Context): Map<String, Any?> {
        val can = canAuthenticate(ctx)
        if (can != "ok") return mapOf("ok" to false, "error" to can)
        reset()
        var strong = false
        val attempts = listOf(true to true, false to true, false to false)
        var last: Exception? = null
        for ((sb, at) in attempts) {
            if (sb && Build.VERSION.SDK_INT < 28) continue
            try {
                KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, KEYSTORE).apply { initialize(spec(sb, at)) }.generateKeyPair()
                strong = sb; last = null
                break
            } catch (e: StrongBoxUnavailableException) { last = e; reset() } catch (e: Exception) { last = e; reset() }
        }
        if (last != null || !enrolled()) {
            val msg = last?.message ?: ""
            return mapOf("ok" to false, "error" to if (msg.contains("enrolled", true) || msg.contains("secure lock", true)) "none_enrolled" else "keystore")
        }
        val chain = try { keyStore().getCertificateChain(ALIAS)?.map { Base64.encodeToString(it.encoded, Base64.NO_WRAP) } ?: emptyList() } catch (_: Exception) { emptyList() }
        return mapOf("ok" to true, "public_key_spki_b64" to publicKey(), "attestation_chain" to (if (chain.size > 1) chain else emptyList<String>()), "strongbox" to strong)
    }

    /**
     * Ask for the fingerprint / face / screen lock and sign [payload] with the Keystore key. [done] gets
     * {ok, signature_b64 (DER ECDSA over SHA-256)} or {ok:false, error: cancelled|lockout|invalidated|no_key|none_enrolled|failed, message?}.
     */
    fun sign(activity: FragmentActivity, payload: String, title: String, subtitle: String, done: (Map<String, Any?>) -> Unit) {
        var answered = false
        fun reply(m: Map<String, Any?>) { if (!answered) { answered = true; done(m) } }
        val sig: Signature
        try {
            val key = keyStore().getKey(ALIAS, null) as? PrivateKey ?: return reply(mapOf("ok" to false, "error" to "no_key"))
            sig = Signature.getInstance("SHA256withECDSA").apply { initSign(key) }
        } catch (_: KeyPermanentlyInvalidatedException) {
            reset(); return reply(mapOf("ok" to false, "error" to "invalidated"))
        } catch (e: Exception) {
            return reply(mapOf("ok" to false, "error" to "failed", "message" to (e.javaClass.simpleName)))
        }
        val can = canAuthenticate(activity)
        if (can != "ok") return reply(mapOf("ok" to false, "error" to can))
        val cb = object : BiometricPrompt.AuthenticationCallback() {
            override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                try {
                    val s = result.cryptoObject?.signature ?: return reply(mapOf("ok" to false, "error" to "failed"))
                    s.update(payload.toByteArray(Charsets.UTF_8))
                    reply(mapOf("ok" to true, "signature_b64" to Base64.encodeToString(s.sign(), Base64.NO_WRAP)))
                } catch (e: Exception) { reply(mapOf("ok" to false, "error" to "failed", "message" to e.javaClass.simpleName)) }
            }
            override fun onAuthenticationError(code: Int, msg: CharSequence) {
                val err = when (code) {
                    BiometricPrompt.ERROR_USER_CANCELED, BiometricPrompt.ERROR_NEGATIVE_BUTTON, BiometricPrompt.ERROR_CANCELED -> "cancelled"
                    BiometricPrompt.ERROR_LOCKOUT, BiometricPrompt.ERROR_LOCKOUT_PERMANENT -> "lockout"
                    BiometricPrompt.ERROR_NO_BIOMETRICS, BiometricPrompt.ERROR_NO_DEVICE_CREDENTIAL -> "none_enrolled"
                    else -> "failed"
                }
                reply(mapOf("ok" to false, "error" to err, "message" to msg.toString()))
            }
            // onAuthenticationFailed = one finger not recognised; the prompt stays up for another try
        }
        try {
            val info = BiometricPrompt.PromptInfo.Builder().setTitle(title).setSubtitle(subtitle).setConfirmationRequired(true)
                .setAllowedAuthenticators(allowed())
            if (Build.VERSION.SDK_INT < 30) info.setNegativeButtonText("Cancel")      // a device-credential prompt has its own cancel
            BiometricPrompt(activity, ContextCompat.getMainExecutor(activity), cb).authenticate(info.build(), BiometricPrompt.CryptoObject(sig))
        } catch (e: Exception) {
            reply(mapOf("ok" to false, "error" to "failed", "message" to e.javaClass.simpleName))
        }
    }
}
