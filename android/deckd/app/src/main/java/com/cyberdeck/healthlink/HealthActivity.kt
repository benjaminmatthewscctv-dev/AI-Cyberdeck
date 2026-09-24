package com.cyberdeck.healthlink

import android.content.Intent
import android.net.Uri
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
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
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.PermissionController
import kotlinx.coroutines.launch

private val Bg = Color(0xFF0A0E14); private val Panel = Color(0xFF151C26); private val Dim = Color(0xFF7A8A9A)
private val Teal = Color(0xFF3CC8BE); private val Coral = Color(0xFFF0785A); private val Amber = Color(0xFFF0B432)

class HealthActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val prefs = Prefs(this)
        Sync.schedule(this, prefs.auto)
        setContent {
            MaterialTheme(colorScheme = darkColorScheme(primary = Teal, secondary = Coral, background = Bg, surface = Panel)) {
                Screen(prefs)
            }
        }
    }

    @Composable
    private fun Screen(prefs: Prefs) {
        val scope = rememberCoroutineScope()
        var refresh by remember { mutableIntStateOf(0) }
        var sdk by remember { mutableIntStateOf(HealthData.sdkStatus(this)) }
        var granted by remember { mutableStateOf<Set<String>>(emptySet()) }
        var background by remember { mutableStateOf<Boolean?>(null) }
        var busy by remember { mutableStateOf(false) }
        var deck by remember { mutableStateOf(prefs.deckUrl) }
        var pc by remember { mutableStateOf(prefs.pcUrl) }
        var token by remember { mutableStateOf(prefs.token) }
        var auto by remember { mutableStateOf(prefs.auto) }

        val ask = rememberLauncherForActivityResult(PermissionController.createRequestPermissionResultContract()) { refresh++ }

        LaunchedEffect(refresh) {
            sdk = HealthData.sdkStatus(this@HealthActivity)
            if (sdk == HealthConnectClient.SDK_AVAILABLE) {
                val c = HealthData.client(this@HealthActivity)
                granted = c.permissionController.getGrantedPermissions()
                background = HealthData.backgroundAvailable(c)
            }
        }

        Column(Modifier.fillMaxSize().background(Bg).systemBarsPadding().verticalScroll(rememberScrollState()).padding(16.dp),
               verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text("Health Link", fontSize = 26.sp, fontWeight = FontWeight.Bold, color = Teal)
            Text("Wearable readings from Health Connect to the deck, as timestamped ground truth for the WiFi sensing.",
                 color = Dim, fontSize = 14.sp)

            // ---- Health Connect
            Section("Health Connect") {
                when (sdk) {
                    HealthConnectClient.SDK_AVAILABLE -> {
                        val n = HealthData.grantedTypes(granted).size
                        Line(if (n == 0) "No access yet" else "Reading $n of ${HealthData.types.size} kinds of data",
                             if (n == 0) Amber else Teal)
                        val bg = HealthData.extraPermissions.first() in granted
                        Line(when {
                            background == false -> "Background reading not supported by this Health Connect - syncs when the app is open"
                            bg -> "Background reading allowed: syncs every 15 minutes"
                            else -> "Background reading not allowed yet - syncs only while the app is open"
                        }, if (bg) Dim else Amber)
                        Button(onClick = { ask.launch(HealthData.readPermissions + HealthData.extraPermissions) }) {
                            Text(if (n == 0) "Grant access" else "Change access")
                        }
                    }
                    HealthConnectClient.SDK_UNAVAILABLE_PROVIDER_UPDATE_REQUIRED -> {
                        Line("Health Connect needs installing or updating", Amber)
                        Button(onClick = {
                            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("market://details?id=${HealthData.PROVIDER}&url=healthconnect%3A%2F%2Fonboarding")))
                        }) { Text("Get Health Connect") }
                    }
                    else -> Line("Health Connect is not available on this phone", Coral)
                }
                Text("Samsung Health: open Samsung Health > Settings > Health Connect and allow it to write heart rate, sleep, " +
                     "steps, blood oxygen and exercise. For more heart-rate samples set the watch's heart rate to \"Measure continuously\".",
                     color = Dim, fontSize = 13.sp)
            }

            // ---- Destinations
            Section("Where it goes") {
                OutlinedTextField(deck, { deck = it }, label = { Text("Deckhub (health-ingest)") }, singleLine = true,
                                  modifier = Modifier.fillMaxWidth())
                OutlinedTextField(pc, { pc = it }, label = { Text("Second address (optional - leave empty; the PC pulls from the deck)") }, singleLine = true,
                                  modifier = Modifier.fillMaxWidth())
                OutlinedTextField(token, { token = it }, label = { Text("Deck token") }, singleLine = true,
                                  visualTransformation = PasswordVisualTransformation(),
                                  keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password), modifier = Modifier.fillMaxWidth())
                Row {
                    Button(onClick = { prefs.deckUrl = deck; prefs.pcUrl = pc; prefs.token = token; deck = prefs.deckUrl; pc = prefs.pcUrl; refresh++ }) { Text("Save") }
                    Spacer(Modifier.width(12.dp))
                    Text("Over Tailscale - keep the Tailscale app connected.", color = Dim, fontSize = 13.sp,
                         modifier = Modifier.padding(top = 10.dp))
                }
            }

            // ---- Sync
            Section("Sync") {
                Row {
                    Switch(checked = auto, onCheckedChange = { auto = it; prefs.auto = it; Sync.schedule(this@HealthActivity, it) })
                    Spacer(Modifier.width(12.dp))
                    Text("Automatically every 15 minutes", color = Color.White, modifier = Modifier.padding(top = 12.dp))
                }
                Button(enabled = !busy, onClick = {
                    busy = true
                    scope.launch { Sync.run(this@HealthActivity, "now"); busy = false; refresh++ }
                }) { Text(if (busy) "Syncing..." else "Sync now") }
                val r = remember(refresh, busy) { prefs.lastRun }
                val hr = remember(refresh, busy) { prefs.lastHr }
                Line("Last: $r", Dim)
                if (hr.isNotBlank()) Line("Newest heart rate: $hr", Coral)
                Line("Waiting to send: ${remember(refresh, busy) { Outbox(this@HealthActivity, prefs).pending() }} batches", Dim)
            }

            OutlinedButton(onClick = { startActivity(Intent(this@HealthActivity, PrivacyActivity::class.java)) }) {
                Text("What is read and where it goes")
            }
        }
    }
}

@Composable
private fun Section(title: String, content: @Composable () -> Unit) {
    Card(colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(14.dp), modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(title, fontWeight = FontWeight.Bold, color = Color.White, fontSize = 17.sp)
            content()
        }
    }
}

@Composable
private fun Line(text: String, color: Color) = Text(text, color = color, fontSize = 14.sp)
