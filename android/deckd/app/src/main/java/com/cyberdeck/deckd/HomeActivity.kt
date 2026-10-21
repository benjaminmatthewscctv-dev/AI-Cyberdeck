package com.cyberdeck.deckd

import android.Manifest
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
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
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.app.NotificationCompat
import androidx.lifecycle.lifecycleScope
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.cyberdeck.gaugelink.BuildConfig
import com.cyberdeck.gaugelink.MainActivity
import com.cyberdeck.gaugelink.Updater
import com.cyberdeck.healthlink.HealthActivity
import com.cyberdeck.healthlink.Outbox
import com.cyberdeck.healthlink.Prefs
import com.cyberdeck.healthlink.Sync
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.concurrent.TimeUnit

private val Bg = Deck.Bg; private val Panel = Deck.Panel; private val Dim = Deck.Dim
private val Teal = Deck.Acc; private val Coral = Deck.Coral; private val Amber = Deck.Warn
private const val DECK = "http://100.100.233.56"

/**
 * DeckD - the deck's development tools in one app, updated over the air from deckhub.
 *
 *   Gauge Display   the DiaGauge display: USB or deckhub connection, second screen, mirroring, display firmware (was Gauge Link)
 *   Health Link     wearable readings from Health Connect to deckhub as ground truth for the WiFi sensing (was its own app)
 *
 * Updates: deckhub publishes version.json + the APK (release.sh); this screen checks on opening (at most every 6 hours) and a
 * background job checks every 6 hours and posts a notification when a newer build is there. Install downloads it, checks the
 * SHA-256, and installs over itself - after the first time without an Android prompt (Android 12+).
 */
class HomeActivity : ComponentActivity() {
    private val release = mutableStateOf<Updater.Release?>(null)
    private val updateMsg = mutableStateOf("")
    private val progress = mutableIntStateOf(-1)
    private val healthLine = mutableStateOf("")
    private val programs = mutableStateMapOf<String, Pair<String, String>>()   // name -> (label, state)
    private val deckLine = mutableStateOf("")
    private val sensorsOn = mutableStateOf(true)
    private val btOn = mutableStateOf(true)
    private val btLine = mutableStateOf("")

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Sync.schedule(this, Prefs(this).auto)                           // Health Link keeps syncing whether or not its screen is opened
        UpdateCheck.schedule(this)
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        sensorsOn.value = getSharedPreferences("deckhub", 0).getBoolean("phone_sensors", true)
        btOn.value = getSharedPreferences("deckhub", 0).getBoolean("bt_link", true)
        if (btOn.value && !BtLink.hasPermission(this)) requestPermissions(arrayOf(Manifest.permission.BLUETOOTH_CONNECT), 3) else BtLink.startIfAllowed(this)
        setContent { DeckTheme { Screen() } }
        if (System.currentTimeMillis() - Updater.lastCheck(this) > 6 * 3600_000L) checkUpdates(quiet = true)
    }

    override fun onStop() {
        super.onStop()
        // leaving the app (no deck window either): the deck goes back to looking for known networks after a grace period
        if (!BtLink.deckWindowOpen && !isChangingConfigurations) BtLink.service?.windowClosed()
    }

    override fun onResume() {
        super.onResume()
        refreshDeck()
        val p = Prefs(this)
        healthLine.value = listOfNotNull(p.lastHr.takeIf { it.isNotBlank() }?.let { "Newest heart rate $it" },
                                         Outbox(this, p).pending().takeIf { it > 0 }?.let { "$it batches waiting to send" })
            .joinToString(" · ").ifBlank { "Not synced yet" }
    }

    private fun checkUpdates(quiet: Boolean = false) {
        if (!quiet) updateMsg.value = "Checking deckhub…"
        lifecycleScope.launch(Dispatchers.IO) {
            val r = runCatching { Updater.check(this@HomeActivity) }
            withContext(Dispatchers.Main) {
                r.onSuccess { release.value = it; updateMsg.value = if (it == null) "DeckD is up to date" else "Version ${it.name} is available" }
                 .onFailure { if (!quiet) updateMsg.value = it.message ?: "update check failed" }
            }
        }
    }

    private fun install() {
        val r = release.value ?: return
        if (!Updater.canInstall(this)) {
            updateMsg.value = "Allow DeckD to install updates, then tap Install again"; Updater.openInstallPermission(this); return
        }
        progress.intValue = 0; updateMsg.value = "Downloading ${r.name}…"
        lifecycleScope.launch(Dispatchers.IO) {
            val res = runCatching { Updater.install(this@HomeActivity, Updater.download(this@HomeActivity, r) { progress.intValue = it }) }
            withContext(Dispatchers.Main) {
                progress.intValue = -1
                updateMsg.value = res.fold({ "Installing ${r.name}…" }, { it.message ?: "update failed" })
            }
        }
    }

    private fun open(url: String) = startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))

    /** The deck's state and its reserved programs (cyberdeck app on the Pi, :8130). */
    private fun refreshDeck() {
        lifecycleScope.launch(Dispatchers.IO) {
            val r = runCatching { DeckApi.state(this@HomeActivity) }
            withContext(Dispatchers.Main) {
                r.onSuccess { s ->
                    val links = s.optJSONObject("links"); val radar = s.optJSONObject("radar"); val nav = s.optJSONObject("nav")
                    deckLine.value = listOfNotNull(
                        "cyberbuff " + (if (links?.optBoolean("giga") == true) "usb" else "off"),
                        "Rad " + (radar?.optString("source") ?: "none"),
                        radar?.optString("alert")?.takeIf { it.isNotBlank() }?.let { "ALERT $it" },
                        nav?.takeIf { it.optBoolean("active") }?.let { "to " + it.optString("dest") },
                        if (s.optJSONObject("phone")?.optBoolean("linked") == true) "phone linked" else null).joinToString(" · ")
                    val pr = s.optJSONObject("programs") ?: org.json.JSONObject()
                    programs.clear()
                    for (k in pr.keys()) { val o = pr.getJSONObject(k); programs[k] = o.optString("label", k) to o.optString("state", "?") }
                }.onFailure { deckLine.value = "deck app not reachable (${DeckApi.host(this@HomeActivity)}:${DeckApi.PORT})" }
            }
        }
    }

    private fun program(name: String, start: Boolean) {
        lifecycleScope.launch(Dispatchers.IO) {
            val r = runCatching { DeckApi.program(this@HomeActivity, name, start) }
            withContext(Dispatchers.Main) { r.onFailure { updateMsg.value = it.message ?: "deck app not reachable" } }
            delay(1500); withContext(Dispatchers.Main) { refreshDeck() }
        }
    }

    private fun setBt(on: Boolean) {
        getSharedPreferences("deckhub", 0).edit().putBoolean("bt_link", on).apply(); btOn.value = on
        if (!on) { BtLink.stop(this); return }
        if (!BtLink.hasPermission(this)) { requestPermissions(arrayOf(Manifest.permission.BLUETOOTH_CONNECT), 3); return }
        BtLink.startIfAllowed(this)
    }

    private fun setSensors(on: Boolean) {
        getSharedPreferences("deckhub", 0).edit().putBoolean("phone_sensors", on).apply(); sensorsOn.value = on
        if (!on) { PhoneSensorsService.stop(this); return }
        if (!PhoneSensorsService.hasPermission(this)) { requestPermissions(arrayOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION), 2); return }
        PhoneSensorsService.startIfAllowed(this)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == 2 && grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED) PhoneSensorsService.startIfAllowed(this)
        if (requestCode == 3 && grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED) BtLink.startIfAllowed(this)
    }

    @Composable
    private fun Screen() {
        LaunchedEffect(Unit) { while (true) { Updater.lastResult?.let { updateMsg.value = it; Updater.lastResult = null }; btLine.value = BtLink.status + (BtLink.lastStateAt.takeIf { it > 0 }?.let { " · state ${(System.currentTimeMillis() - it) / 1000}s ago" } ?: ""); delay(500) } }
        Column(Modifier.fillMaxSize().background(Bg).systemBarsPadding().verticalScroll(rememberScrollState()).padding(16.dp),
               verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(verticalAlignment = Alignment.Bottom) {
                Text("cyberdeck", color = Teal, fontSize = 30.sp, fontWeight = FontWeight.Bold)
                Spacer(Modifier.width(10.dp))
                Text("DeckD v${BuildConfig.VERSION_NAME}", color = Dim, fontSize = 14.sp, modifier = Modifier.padding(bottom = 5.dp))
            }
            Text(deckLine.value.ifBlank { "The deck's window, sensors and tools on the phone. Updates arrive from deckhub over Tailscale." }, color = Dim, fontSize = 13.sp)

            // ---- the deck itself
            DeckCard("Cyberdeck", "The deck's window: STATS, RADAR, RAD, MAP (God's Eye View on this phone), MAP SET, CAM. Set a destination, see detections.",
                     Teal, onOpen = { startActivity(Intent(this@HomeActivity, DeckActivity::class.java)) })
            DeckCard("Phone sensors", "GPS, heading and barometer from this phone to the deck, a few times a second, and radar alerts as notifications.", Amber) {
                Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 6.dp)) {
                    Switch(checked = sensorsOn.value, onCheckedChange = { setSensors(it) },
                           colors = SwitchDefaults.colors(checkedThumbColor = Bg, checkedTrackColor = Teal))
                    Spacer(Modifier.width(10.dp))
                    Text(if (PhoneSensorsService.running) "streaming to the deck" else if (sensorsOn.value) "on (starts with the deck window)" else "off", color = Dim, fontSize = 13.sp)
                }
            }
            DeckCard("Bluetooth link", "A direct channel to the Pi, like Android Auto's: deck state, radar alerts and your sensors with no network, and the Pi's WiFi address for the map and camera. Pair the deck once in Bluetooth settings.", Teal) {
                Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 6.dp)) {
                    Switch(checked = btOn.value, onCheckedChange = { setBt(it) }, colors = SwitchDefaults.colors(checkedThumbColor = Bg, checkedTrackColor = Teal))
                    Spacer(Modifier.width(10.dp))
                    Text(btLine.value.ifBlank { BtLink.status }, color = if (BtLink.connected) Teal else Dim, fontSize = 13.sp, modifier = Modifier.weight(1f))
                }
                if (BtLink.connectStatus.isNotBlank()) Text(BtLink.connectStatus, color = Dim, fontSize = 12.sp, modifier = Modifier.padding(top = 4.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.padding(top = 6.dp)) {
                    Button(onClick = { BtLink.connect(this@HomeActivity) }) { Text("Connect") }
                    OutlinedButton(onClick = { BtLink.release() }) { Text("Release") }
                    OutlinedButton(onClick = { startActivity(Intent(android.provider.Settings.ACTION_BLUETOOTH_SETTINGS)) }) { Text("Pair") }
                }
            }
            DeckCard("Programs", "In reserve until selected, so the Pi stays free; back to reserve when idle.", Coral) { ProgramChips() }

            // ---- updates
            Card(colors = CardDefaults.cardColors(containerColor = if (release.value != null) Color(0xFF123A37) else Panel),
                 shape = RoundedCornerShape(14.dp), modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(release.value?.let { "Update available: ${it.name}" } ?: (if (Updater.IS_DEV) "Updates (dev channel, from the deck)" else "Updates"), color = Color.White, fontWeight = FontWeight.Bold)
                    release.value?.notes?.takeIf { it.isNotBlank() }?.let { Text(it, color = Color(0xFFB8C4D0), fontSize = 13.sp) }
                    if (updateMsg.value.isNotBlank()) Text(updateMsg.value, color = Color.White, fontSize = 14.sp)
                    if (progress.intValue >= 0) LinearProgressIndicator(progress = { progress.intValue / 100f }, modifier = Modifier.fillMaxWidth())
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        if (release.value != null) Button(onClick = { install() }, enabled = progress.intValue < 0) { Text("Install ${release.value!!.name}") }
                        OutlinedButton(onClick = { checkUpdates() }) { Text("Check for updates") }
                    }
                }
            }

            // ---- tools
            Tool("BIMO display", "This phone on the dash display, Android-Auto style: mirror the screen, media through the display or the car, GPS + sensors shared, direct or via the Pi.\n${bimoLine()}",
                 Amber) { startActivity(Intent(this@HomeActivity, com.cyberdeck.bimo.BimoActivity::class.java)) }
            Tool("Gauge Display", "The DiaGauge display: USB or deckhub connection, second screen, mirroring, photos and text, display controls and firmware.",
                 Teal) { startActivity(Intent(this@HomeActivity, MainActivity::class.java)) }
            Tool("Health Link", "Wearable readings from Health Connect to deckhub, as timestamped ground truth for the WiFi sensing.\n${healthLine.value}",
                 Coral) { startActivity(Intent(this@HomeActivity, HealthActivity::class.java)) }

            // ---- deck pages (Tailscale)
            Card(colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(14.dp), modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("Deck pages", color = Color.White, fontWeight = FontWeight.Bold)
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedButton(onClick = { open("$DECK:8001/") }) { Text("Camera") }
                        OutlinedButton(onClick = { open("$DECK:8000/") }) { Text("CSI dashboard") }
                    }
                }
            }
        }
    }

    private fun bimoLine(): String = if (com.cyberdeck.bimo.BimoLink.running) com.cyberdeck.bimo.BimoLink.status else "off"

    @OptIn(ExperimentalLayoutApi::class)
    @Composable
    private fun ProgramChips() {
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.padding(top = 8.dp)) {
            if (programs.isEmpty()) Text("no programs reported", color = Dim, fontSize = 13.sp)
            for ((name, v) in programs.toSortedMap()) {
                val on = v.second == "active" || v.second == "starting"
                DeckChip("${v.first}: ${v.second}", on, warn = v.second == "system") { program(name, !on) }
            }
            DeckChip("refresh", false) { refreshDeck() }
        }
    }

    @Composable
    private fun Tool(title: String, text: String, accent: Color, onOpen: () -> Unit) {
        Card(colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(14.dp),
             modifier = Modifier.fillMaxWidth().clickable { onOpen() }) {
            Row(Modifier.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(title, color = accent, fontSize = 19.sp, fontWeight = FontWeight.Bold)
                    Text(text, color = Dim, fontSize = 13.sp)
                }
                Text("›", color = accent, fontSize = 30.sp, modifier = Modifier.padding(start = 12.dp))
            }
        }
    }
}

/** Every 6 hours: is there a newer DeckD on deckhub? Then a notification that opens DeckD's home, where Install is one tap. */
class UpdateCheck(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        val r = runCatching { Updater.check(applicationContext) }.getOrNull() ?: return Result.success()
        val nm = applicationContext.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel("updates", "DeckD updates", NotificationManager.IMPORTANCE_DEFAULT))
        val open = PendingIntent.getActivity(applicationContext, 0, Intent(applicationContext, HomeActivity::class.java),
                                             PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        nm.notify(7001, NotificationCompat.Builder(applicationContext, "updates")
            .setSmallIcon(android.R.drawable.stat_sys_download_done)
            .setContentTitle("DeckD ${r.name} is available")
            .setContentText(r.notes.ifBlank { "Tap to install it from deckhub" })
            .setContentIntent(open).setAutoCancel(true).build())
        return Result.success()
    }

    companion object {
        fun schedule(context: Context) {
            val req = PeriodicWorkRequestBuilder<UpdateCheck>(6, TimeUnit.HOURS)
                .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()).build()
            WorkManager.getInstance(context).enqueueUniquePeriodicWork("deckd-update-check", ExistingPeriodicWorkPolicy.KEEP, req)
        }
    }
}
