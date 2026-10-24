package com.cyberdeck.bimo

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.cyberdeck.deckd.Deck
import com.cyberdeck.deckd.DeckApi
import com.cyberdeck.deckd.DeckCard
import com.cyberdeck.deckd.DeckChip
import com.cyberdeck.deckd.DeckLabel
import com.cyberdeck.deckd.DeckTheme
import kotlinx.coroutines.delay

/**
 * BIMO display: this phone on the dash display, Android-Auto style without the rest. Mirror the screen, play the phone's media
 * through the display and the car (or the 3.5 mm jack when one is plugged in), share GPS + sensors and the internet connection.
 * Target: the display itself, or the cyberdeck Pi which relays and mixes. The display can flip the same switches from its panel.
 */
class BimoActivity : ComponentActivity() {
    private val tick = mutableIntStateOf(0)
    private val displayHost = mutableStateOf("")
    private val displayOut = mutableIntStateOf(-1)
    private val displayOutMsg = mutableStateOf("")
    // the second screen (owner 2026-10-23): the cyberdeck has the phone draw a separate landscape screen at the display's size
    // (phone_screen.py on the Pi, over Wireless debugging) - the phone stays in portrait, the display gets a full-size screen
    private val ssOn = mutableStateOf(false)
    private val ssState = mutableStateOf("")
    private fun ssPoll() = Thread {
        val r = runCatching { DeckApi.get(this, "/phone_screen", 3000) }.getOrNull()
        if (r != null && r.code == 200) {
            val j = r.json; ssOn.value = j.optBoolean("on")
            val st = j.optString("state"); val note = j.optString("note"); val fps = j.optDouble("fps", -1.0)
            ssState.value = st + (if (fps >= 0) "  ·  %.0f fps".format(fps) else "") + (if (note.isNotBlank()) "\n" + note else "")
        } else ssState.value = "the cyberdeck at ${DeckApi.host(this)} is not answering"
    }.start()
    private fun ssSet(on: Boolean) {
        ssOn.value = on; ssState.value = if (on) "starting..." else "stopping..."
        if (on && BimoLink.want(this, "mirror")) { BimoLink.setWant(this, "mirror", false); apply() }   // one screen source at a time
        Thread { runCatching { DeckApi.post(this, "/phone_screen", org.json.JSONObject().put("on", on)) }; Thread.sleep(1500); ssPoll() }.start()
    }

    private fun setDisplayOut(mode: Int) {
        displayOut.intValue = mode
        val ok = BimoService.instance?.displayAudioOut(mode) == true
        displayOutMsg.value = if (ok) "sent to the display" else "start the link with GPS + sensors on first"
    }

    private val projectionLauncher = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { res ->
        if (res.resultCode == Activity.RESULT_OK && res.data != null)
            startForegroundService(Intent(this, BimoService::class.java).putExtra(BimoService.EXTRA_CODE, res.resultCode).putExtra(BimoService.EXTRA_DATA, res.data))
        else BimoLink.status = "capture permission denied"
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        displayHost.value = BimoLink.displayHost(this)
        BimoLink.refreshHeadset(this)
        BimoLink.onChange = { runOnUiThread { tick.intValue++ } }
        setContent { DeckTheme { Screen() } }
    }

    override fun onDestroy() { BimoLink.onChange = null; super.onDestroy() }

    private fun start() {
        BimoLink.setDisplayHost(this, displayHost.value)
        val want = mutableListOf<String>()
        if (BimoLink.want(this, "audio")) want += Manifest.permission.RECORD_AUDIO
        if (BimoLink.want(this, "sensors")) want += Manifest.permission.ACCESS_FINE_LOCATION
        if (Build.VERSION.SDK_INT >= 33) want += Manifest.permission.POST_NOTIFICATIONS
        val missing = want.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (missing.isNotEmpty()) { requestPermissions(missing.toTypedArray(), 9); return }
        if (BimoLink.want(this, "mirror") || BimoLink.want(this, "audio")) {
            if (BimoService.hasProjection() && BimoLink.running) { BimoService.apply(this); return }
            val mpm = getSystemService(Context.MEDIA_PROJECTION_SERVICE) as MediaProjectionManager
            projectionLauncher.launch(mpm.createScreenCaptureIntent())        // one prompt covers the screen and the media audio
        } else startForegroundService(Intent(this, BimoService::class.java))
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == 9) start()
        if (requestCode == 10 && grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED) BimoVoiceService.start(this)
    }

    private fun startVoice() {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) { requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 10); return }
        BimoVoiceService.start(this)
    }

    private fun apply() { BimoLink.setDisplayHost(this, displayHost.value); if (BimoLink.running) BimoService.apply(this) }

    @Composable
    private fun Screen() {
        val t = tick.intValue
        LaunchedEffect(Unit) { while (true) { delay(1000); tick.intValue++ } }
        val viaDeck = BimoLink.target(this) == "deck"
        val route = BimoLink.audioRoute(this)
        Column(Modifier.fillMaxSize().background(Deck.Bg).systemBarsPadding().verticalScroll(rememberScrollState()).padding(16.dp),
               verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text("BIMO display", color = Deck.Acc, fontSize = 26.sp)
            Text(BimoLink.status + (if (t < 0) "" else ""), color = if (BimoLink.running) Deck.Ok else Deck.Dim, fontSize = 13.sp)

            DeckCard("Send to", "") {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 8.dp)) {
                    DeckChip("Display direct", !viaDeck) { BimoLink.setTarget(this@BimoActivity, "display"); apply() }
                    DeckChip("Via cyberdeck", viaDeck) { BimoLink.setTarget(this@BimoActivity, "deck"); apply() }
                }
                if (!viaDeck) OutlinedTextField(value = displayHost.value, onValueChange = { displayHost.value = it }, singleLine = true,
                    label = { Text("display address (blank = find its beacon)") }, modifier = Modifier.fillMaxWidth().padding(top = 8.dp))
                else Text("the Pi at ${DeckApi.host(this@BimoActivity)} relays mirror, sensors and audio to the display and mixes the audio with its voice",
                          color = Deck.Dim, fontSize = 12.sp, modifier = Modifier.padding(top = 6.dp))
                if (BimoLink.resolvedHost.isNotBlank()) Text("linked: ${BimoLink.resolvedHost}", color = Deck.Dim, fontSize = 12.sp, modifier = Modifier.padding(top = 4.dp))
            }

            LaunchedEffect(Unit) { while (true) { ssPoll(); delay(3000) } }
            DeckCard("Second screen (via cyberdeck)", "Your phone draws a separate landscape screen sized to the display; the phone itself stays in portrait or locked. Needs the cyberdeck on and the phone paired with it (Wireless debugging). Turns plain mirroring off.") {
                Toggle("Second screen on the display", ssState.value, ssOn.value) { ssSet(it) }
            }

            DeckCard("What", "") {
                Toggle("Mirror this screen", BimoLink.mirrorStatus, BimoLink.want(this@BimoActivity, "mirror")) { BimoLink.setWant(this@BimoActivity, "mirror", it); apply() }
                Toggle("Media audio to the display / car", BimoLink.audioStatus, BimoLink.want(this@BimoActivity, "audio")) { BimoLink.setWant(this@BimoActivity, "audio", it); apply() }
                Toggle("GPS + sensors to the display", BimoLink.hubStatus, BimoLink.want(this@BimoActivity, "sensors")) { BimoLink.setWant(this@BimoActivity, "sensors", it); apply() }
            }

            DeckCard("Audio route", "Auto: the display (speaker + the car line-out) until a 3.5 mm jack is plugged into the phone, then the phone plays into the car itself.") {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 8.dp)) {
                    DeckChip("Auto", route == "auto") { BimoLink.setAudioRoute(this@BimoActivity, "auto"); apply() }
                    DeckChip("Display", route == "display") { BimoLink.setAudioRoute(this@BimoActivity, "display"); apply() }
                    DeckChip("Phone jack", route == "phone") { BimoLink.setAudioRoute(this@BimoActivity, "phone"); apply() }
                }
                Text(if (BimoLink.headsetPlugged) "3.5 mm jack: plugged in" else "3.5 mm jack: not plugged", color = if (BimoLink.headsetPlugged) Deck.Warn else Deck.Dim,
                     fontSize = 12.sp, modifier = Modifier.padding(top = 6.dp))
            }

            DeckCard("Display output", "Where the display plays everything (BIMO's voice, this phone's media, alerts). The display has no plug sensor: Auto is the car line-out while the cyberdeck is on its hub, else its own speaker. Needs the sensors link running.") {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 8.dp)) {
                    DeckChip("Auto", displayOut.intValue == 0) { setDisplayOut(0) }
                    DeckChip("Speaker", displayOut.intValue == 1) { setDisplayOut(1) }
                    DeckChip("Car 3.5 mm", displayOut.intValue == 2) { setDisplayOut(2) }
                }
                if (displayOutMsg.value.isNotBlank()) Text(displayOutMsg.value, color = Deck.Dim, fontSize = 12.sp, modifier = Modifier.padding(top = 4.dp))
            }

            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = { start() }) { Text(if (BimoLink.running) "Apply" else "Start") }
                OutlinedButton(onClick = { BimoService.stop(this@BimoActivity) }) { Text("Stop") }
            }

            DeckCard("Hey BIMO", "Say \"Hey BIMO, navigate to <place>\" (or \"stop navigation\") to route the deck's GPS, or just talk to him: his answer comes from his brain through the deck, voiced on the display, and every exchange goes into his training.") {
                Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 6.dp)) {
                    Switch(checked = BimoVoiceService.running, onCheckedChange = { on -> if (on) startVoice() else BimoVoiceService.stop(this@BimoActivity) },
                           colors = SwitchDefaults.colors(checkedThumbColor = Deck.Bg, checkedTrackColor = Deck.Acc))
                    Spacer(Modifier.width(10.dp))
                    Text(BimoVoiceService.status, color = if (BimoVoiceService.running) Deck.Ok else Deck.Dim, fontSize = 13.sp)
                }
                if (BimoVoiceService.lastHeard.isNotBlank()) Text("heard: ${BimoVoiceService.lastHeard}", color = Deck.Dim, fontSize = 12.sp, modifier = Modifier.padding(top = 4.dp))
                if (BimoVoiceService.lastReply.isNotBlank()) Text("BIMO: ${BimoVoiceService.lastReply}", color = Deck.Text, fontSize = 12.sp, modifier = Modifier.padding(top = 2.dp))
            }

            DeckCard("Share the internet", "The display and the Pi get online through this phone's hotspot. Android only lets you switch it on yourself; this opens the tethering page. ${BimoLink.ownAddresses().joinToString("  ")}") {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 8.dp)) {
                    OutlinedButton(onClick = { openTethering() }) { Text("Hotspot settings") }
                }
            }

            DeckCard("Touch from the display", "Lets the display tap, swipe and press Back / Home on this phone while it is mirrored (gestures only). Enable DeckD once under Accessibility." +
                     if (BimoTouchService.instance != null) "\nenabled" else "\noff") {
                Row(modifier = Modifier.padding(top = 8.dp)) { OutlinedButton(onClick = { startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) }) { Text("Accessibility settings") } }
            }

            DeckCard("Mirror quality", "") {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.padding(top = 8.dp)) {
                    DeckLabel("width", Modifier.padding(top = 6.dp))
                    for (w in listOf(540, 720, 900)) DeckChip("$w", BimoLink.width(this@BimoActivity) == w) { prefs().edit().putInt("width", w).apply(); tick.intValue++ }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.padding(top = 8.dp)) {
                    DeckLabel("fps", Modifier.padding(top = 6.dp))
                    for (f in listOf(6, 12, 20)) DeckChip("$f", BimoLink.fps(this@BimoActivity) == f) { prefs().edit().putInt("fps", f).apply(); tick.intValue++ }
                }
                Text("changes to width / fps apply to the next Start", color = Deck.Dim, fontSize = 12.sp, modifier = Modifier.padding(top = 6.dp))
            }
            Text("Media audio uses Android's playback capture: music and navigation apps that allow it are heard on the display and the car; apps that block capture stay silent there. 16 kHz mono (the display's amplifier rate).",
                 color = Deck.Dim, fontSize = 12.sp)
        }
    }

    @Composable
    private fun Toggle(label: String, status: String, on: Boolean, onChange: (Boolean) -> Unit) {
        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 6.dp)) {
            Switch(checked = on, onCheckedChange = onChange, colors = SwitchDefaults.colors(checkedThumbColor = Deck.Bg, checkedTrackColor = Deck.Acc))
            Spacer(Modifier.width(10.dp))
            Column { Text(label, color = Deck.Text, fontSize = 14.sp); if (status.isNotBlank()) Text(status, color = Deck.Dim, fontSize = 12.sp) }
        }
    }

    private fun prefs() = getSharedPreferences(BimoLink.PREFS, 0)

    private fun openTethering() {
        val direct = Intent().setClassName("com.android.settings", "com.android.settings.TetherSettings")
        runCatching { startActivity(direct) }.onFailure { runCatching { startActivity(Intent(Settings.ACTION_WIRELESS_SETTINGS)) } }
    }
}
