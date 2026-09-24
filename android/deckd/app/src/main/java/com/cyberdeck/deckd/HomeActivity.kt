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
import androidx.compose.material3.darkColorScheme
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

private val Bg = Color(0xFF0A0E14); private val Panel = Color(0xFF151C26); private val Dim = Color(0xFF7A8A9A)
private val Teal = Color(0xFF3CC8BE); private val Coral = Color(0xFFF0785A); private val Amber = Color(0xFFF0B432)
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

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Sync.schedule(this, Prefs(this).auto)                           // Health Link keeps syncing whether or not its screen is opened
        UpdateCheck.schedule(this)
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        setContent { MaterialTheme(colorScheme = darkColorScheme(primary = Teal, background = Bg, surface = Panel)) { Screen() } }
        if (System.currentTimeMillis() - Updater.lastCheck(this) > 6 * 3600_000L) checkUpdates(quiet = true)
    }

    override fun onResume() {
        super.onResume()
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

    @Composable
    private fun Screen() {
        LaunchedEffect(Unit) { while (true) { Updater.lastResult?.let { updateMsg.value = it; Updater.lastResult = null }; delay(500) } }
        Column(Modifier.fillMaxSize().background(Bg).systemBarsPadding().verticalScroll(rememberScrollState()).padding(16.dp),
               verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Row(verticalAlignment = Alignment.Bottom) {
                Text("DeckD", color = Teal, fontSize = 30.sp, fontWeight = FontWeight.Bold)
                Spacer(Modifier.width(10.dp))
                Text("v${BuildConfig.VERSION_NAME}", color = Dim, fontSize = 14.sp, modifier = Modifier.padding(bottom = 5.dp))
            }
            Text("The cyberdeck's development tools. Updates arrive from deckhub over Tailscale.", color = Dim, fontSize = 14.sp)

            // ---- updates
            Card(colors = CardDefaults.cardColors(containerColor = if (release.value != null) Color(0xFF123A37) else Panel),
                 shape = RoundedCornerShape(14.dp), modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(release.value?.let { "Update available: ${it.name}" } ?: "Updates", color = Color.White, fontWeight = FontWeight.Bold)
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
