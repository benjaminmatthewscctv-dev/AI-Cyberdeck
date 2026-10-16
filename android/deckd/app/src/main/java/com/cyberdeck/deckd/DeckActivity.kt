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
        BtLink.deckNetwork?.let { getSystemService(ConnectivityManager::class.java).bindProcessToNetwork(it) }
        val host = if (BtLink.deckNetwork != null) BtLink.hosts().firstOrNull() else null
        val start = (if (host != null) "http://$host:${DeckApi.PORT}" else DeckApi.base(this)) + "/"
        setContent {
            DeckTheme {
                val canBack = remember { mutableStateOf(false) }
                BackHandler(enabled = canBack.value) { web?.goBack() }
                Box(Modifier.fillMaxSize().background(Deck.Bg).systemBarsPadding()) {
                    AndroidView(factory = { ctx ->
                        WebView(ctx).apply {
                            layoutParams = ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
                            settings.javaScriptEnabled = true; settings.domStorageEnabled = true; settings.mediaPlaybackRequiresUserGesture = false
                            settings.useWideViewPort = true; settings.loadWithOverviewMode = true; settings.mixedContentMode = android.webkit.WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
                            setBackgroundColor(0xFF0A0E14.toInt())
                            webChromeClient = WebChromeClient()
                            webViewClient = object : WebViewClient() {
                                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean = false
                                override fun doUpdateVisitedHistory(view: WebView, url: String?, isReload: Boolean) { canBack.value = view.canGoBack() }
                            }
                            loadUrl(start)
                            web = this
                        }
                    }, modifier = Modifier.fillMaxSize())
                }
            }
        }
    }

    override fun onDestroy() { web?.destroy(); web = null; runCatching { getSystemService(ConnectivityManager::class.java).bindProcessToNetwork(null) }; super.onDestroy() }
}
