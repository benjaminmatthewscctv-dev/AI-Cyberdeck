package com.cyberdeck.bimo

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.graphics.Path
import android.media.AudioManager
import android.view.accessibility.AccessibilityEvent
import kotlin.math.abs

/**
 * Taps, swipes and the global keys the BIMO display sends back while this phone is mirrored to it. Enabled once by the user under
 * Settings > Accessibility > DeckD (gestures only; nothing on the screen is read).
 */
class BimoTouchService : AccessibilityService() {
    companion object { @Volatile var instance: BimoTouchService? = null }

    private var downX = 0f; private var downY = 0f; private var downT = 0L
    private val path = Path(); private var moved = false

    override fun onServiceConnected() { instance = this }
    override fun onDestroy() { instance = null; super.onDestroy() }
    override fun onAccessibilityEvent(event: AccessibilityEvent?) {}
    override fun onInterrupt() {}

    /** nx, ny normalised 0..1 of the mirrored screen; s: 1 down, 2 move, 0 up */
    fun touch(nx: Double, ny: Double, s: Int) {
        val dm = resources.displayMetrics
        val x = (nx * dm.widthPixels).toFloat(); val y = (ny * dm.heightPixels).toFloat()
        when (s) {
            1 -> { downX = x; downY = y; downT = System.currentTimeMillis(); path.reset(); path.moveTo(x, y); moved = false }
            2 -> { if (abs(x - downX) > 8 || abs(y - downY) > 8) moved = true; path.lineTo(x, y) }
            0 -> {
                val dur = (System.currentTimeMillis() - downT).coerceIn(40, 2000)
                if (!moved) { path.reset(); path.moveTo(downX, downY); path.lineTo(downX + 1, downY + 1) }
                dispatchGesture(GestureDescription.Builder().addStroke(GestureDescription.StrokeDescription(path, 0, if (moved) dur else 60L)).build(), null, null)
            }
        }
    }

    fun key(k: String) {
        when (k) {
            "back" -> performGlobalAction(GLOBAL_ACTION_BACK)
            "home" -> performGlobalAction(GLOBAL_ACTION_HOME)
            "recent" -> performGlobalAction(GLOBAL_ACTION_RECENTS)
            "power" -> performGlobalAction(GLOBAL_ACTION_LOCK_SCREEN)
            "notifications" -> performGlobalAction(GLOBAL_ACTION_NOTIFICATIONS)
            "volup", "voldown" -> (getSystemService(AUDIO_SERVICE) as AudioManager)
                .adjustVolume(if (k == "volup") AudioManager.ADJUST_RAISE else AudioManager.ADJUST_LOWER, AudioManager.FLAG_SHOW_UI)
        }
    }
}
