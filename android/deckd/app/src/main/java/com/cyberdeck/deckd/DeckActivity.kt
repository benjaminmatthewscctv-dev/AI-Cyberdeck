package com.cyberdeck.deckd

import android.annotation.SuppressLint
import android.os.Bundle
import android.view.ViewGroup
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.runtime.Composable
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.viewinterop.AndroidView
import android.net.ConnectivityManager
import android.webkit.WebResourceError
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay

/**
 * The cyberdeck's own window on the phone: the same page the Pi's 7-inch screen shows (STATS, RADAR, RAD, MAP, MAP SET, CAM),
 * served by the cyberdeck app on the Pi, so nothing is duplicated here. God's Eye View inside the MAP tab is rendered by the
 * phone itself (the globe listens on the Pi's address for that). The phone's own position reaches the deck through the Phone
 * sensors service, which this screen starts when it opens.
 */
class DeckActivity : ComponentActivity() {
    private var web: WebView? = null

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        PhoneSensorsService.startIfAllowed(this)
        BtLink.startIfAllowed(this)
        // On DeckNet (the deck's own WiFi, joined through the Bluetooth hand-off) the page and the globe must go through that
        // network, so this process is bound to it while the window is open; everything else on the phone keeps mobile data.
        BtLink.deckWindowOpen = true
        BtLink.deckNetwork?.let { getSystemService(ConnectivityManager::class.java).bindProcessToNetwork(it) }
        if (BtLink.deckNetwork == null) BtLink.connect(this)                 // the hand-off: shared WiFi, else DeckNet through the Pi
        setContent {
            DeckTheme {
                val canBack = remember { mutableStateOf(false) }
                val failed = remember { mutableStateOf(false) }
                val base = remember { mutableStateOf<String?>(null) }           // the address that answered, found off the main thread
                val tick = remember { mutableLongStateOf(0L) }
                LaunchedEffect(Unit) { base.value = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.IO) { DeckApi.reachableBase(this@DeckActivity) } ?: DeckApi.base(this@DeckActivity); if (base.value == null) failed.value = true }
                LaunchedEffect(Unit) { while (true) { delay(1000); tick.longValue += 1 } }
                BackHandler(enabled = canBack.value) { web?.goBack() }
                Box(Modifier.fillMaxSize().background(Deck.Bg).systemBarsPadding()) {
                    val net = BtLink.deckNetwork
                    val host = if (net != null) BtLink.hosts().firstOrNull() else null
                    val start = (if (host != null) "http://$host:${DeckApi.PORT}" else (base.value ?: DeckApi.base(this@DeckActivity))) + "/"
                    // when DeckNet arrives after the page failed, bind to it and load the page there; when the probe finds an address, load it
                    LaunchedEffect(net) { if (net != null) { getSystemService(ConnectivityManager::class.java).bindProcessToNetwork(net); failed.value = false; web?.loadUrl(start) } }
                    LaunchedEffect(base.value) { if (base.value != null && net == null) { failed.value = false; web?.loadUrl(start) } }
                    AndroidView(factory = { ctx ->
                        WebView(ctx).apply {
                            layoutParams = ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
                            settings.javaScriptEnabled = true; settings.domStorageEnabled = true; settings.mediaPlaybackRequiresUserGesture = false
                            settings.useWideViewPort = true; settings.loadWithOverviewMode = true; settings.mixedContentMode = android.webkit.WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
                            setBackgroundColor(0xFF0A0E14.toInt())
                            webChromeClient = WebChromeClient()
                            webViewClient = object : WebViewClient() {
                                var errorThisLoad = false
                                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean = false
                                override fun doUpdateVisitedHistory(view: WebView, url: String?, isReload: Boolean) { canBack.value = view.canGoBack() }
                                override fun onPageStarted(view: WebView, url: String?, favicon: android.graphics.Bitmap?) { errorThisLoad = false }
                                override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) { if (request.isForMainFrame) { errorThisLoad = true; failed.value = true } }
                                override fun onPageFinished(view: WebView, url: String?) { failed.value = errorThisLoad || url.isNullOrBlank() || url.startsWith("about:") }
                            }
                            if (base.value != null) loadUrl(start)
                            web = this
                        }
                    }, modifier = Modifier.fillMaxSize())
                    if (failed.value) BtFallback(tick.longValue) { failed.value = false; web?.loadUrl(start) }
                }
            }
        }
    }

    /** The page cannot load: the deck over Bluetooth instead - radar, the drive, the programs - and the hand-off's progress. */
    @Composable
    private fun BtFallback(tick: Long, retry: () -> Unit) {
        val s = BtLink.lastState; val radar = s?.optJSONObject("radar"); val nav = s?.optJSONObject("nav"); val programs = s?.optJSONObject("programs")
        val age = if (BtLink.lastStateAt > 0) (System.currentTimeMillis() - BtLink.lastStateAt) / 1000 else -1
        Column(Modifier.fillMaxSize().background(Deck.Bg).verticalScroll(rememberScrollState()).padding(16.dp)) {
            Text("cyberdeck over Bluetooth", color = Deck.Acc, fontSize = 22.sp)
            Text(if (BtLink.connected) "linked to ${BtLink.deviceName}" + (if (age >= 0) " · state ${age}s ago" else "") else BtLink.status, color = Deck.Dim, fontSize = 13.sp, modifier = Modifier.padding(top = 4.dp))
            Text("The deck's page needs WiFi. " + BtLink.connectStatus.ifBlank { "Tap Connect to share a network or have the deck raise DeckNet." }, color = Deck.Text, fontSize = 14.sp, modifier = Modifier.padding(top = 10.dp))
            Row(modifier = Modifier.padding(top = 10.dp)) {
                Button(onClick = { BtLink.connect(this@DeckActivity) }) { Text("Connect") }
                Spacer(Modifier.padding(6.dp))
                OutlinedButton(onClick = retry) { Text("Retry page") }
            }
            Spacer(Modifier.height(14.dp))
            DeckLabel("Radar")
            DeckTile(radar?.optString("band")?.ifBlank { null } ?: "untuned", radar?.optString("alert")?.ifBlank { null }?.let { "ALERT $it" } ?: ("no alert · " + (radar?.optString("source") ?: "no bridge")),
                     if (radar?.optString("alert")?.isNotBlank() == true) Deck.Bad else Deck.Key, Modifier.fillMaxWidth().padding(top = 6.dp))
            Spacer(Modifier.height(10.dp)); DeckLabel("Drive")
            DeckTile(nav?.optString("dest")?.ifBlank { null } ?: "no route", if (nav?.optBoolean("active") == true) "${nav.optString("step_text")} in ${nav.optString("step_dist")} · ${nav.optString("remaining")} left · ETA ${nav.optString("eta")}" else (if (nav?.optBoolean("fix") == true) "GPS fix, no route" else "no GPS fix"),
                     if (nav?.optBoolean("off_route") == true) Deck.Warn else Deck.Key, Modifier.fillMaxWidth().padding(top = 6.dp))
            Spacer(Modifier.height(10.dp)); DeckLabel("Programs")
            Row(modifier = Modifier.padding(top = 6.dp)) {
                if (programs != null) for (k in programs.keys()) { val st = programs.optString(k); DeckChip("$k: $st", st == "active" || st == "starting") { Thread { runCatching { DeckApi.program(this@DeckActivity, k, !(st == "active" || st == "starting")) } }.start() }; Spacer(Modifier.padding(4.dp)) }
                else Text("no state yet", color = Deck.Dim, fontSize = 13.sp)
            }
            Text("tick $tick", color = Deck.Bg, fontSize = 1.sp)
        }
    }

    override fun onStart() { super.onStart(); BtLink.deckWindowOpen = true }
    override fun onStop() { super.onStop(); BtLink.deckWindowOpen = false; BtLink.service?.windowClosed() }
    override fun onDestroy() { web?.destroy(); web = null; runCatching { getSystemService(ConnectivityManager::class.java).bindProcessToNetwork(null) }; super.onDestroy() }
}
