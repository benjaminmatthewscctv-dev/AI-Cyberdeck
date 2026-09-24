package com.cyberdeck.healthlink

import android.os.Bundle
import android.widget.ScrollView
import android.widget.TextView
import androidx.activity.ComponentActivity

/** Required by Health Connect: says what is read and where it goes. Also reachable from the app's main screen. */
class PrivacyActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val text = TextView(this).apply {
            setPadding(48, 96, 48, 48); textSize = 15f; setTextColor(0xFFE8EEF4.toInt()); setBackgroundColor(0xFF0A0E14.toInt())
            text = """
                Health Link - what it reads and where it goes

                Read from Health Connect (read only - Health Link never writes or changes anything there):
                heart rate, resting heart rate, heart rate variability, respiratory rate, blood oxygen, body temperature,
                sleep sessions and stages, steps and exercise sessions - each with its time, the app that wrote it and the device
                that measured it.

                Where it goes: only to the addresses set in the app - by default your own deck (deckhub, over your private
                Tailscale network), optionally your own home PC. Nothing is sent anywhere else, there are no accounts, ads or
                analytics. The deck token you enter protects the deck's service.

                Why: the readings are timestamped reference ("ground truth") for the deck's WiFi sensing of presence, breathing
                and heart rate, so its models can be trained and checked against a real wearable.

                The phone keeps unsent readings in the app's private storage until the deck confirms it has them. Removing access
                in Health Connect, or uninstalling the app, stops everything; readings already on the deck stay there
                (~/health/health.db on deckhub).
            """.trimIndent()
        }
        setContentView(ScrollView(this).apply { setBackgroundColor(0xFF0A0E14.toInt()); addView(text) })
    }
}
