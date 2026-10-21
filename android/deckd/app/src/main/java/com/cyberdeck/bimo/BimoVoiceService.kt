package com.cyberdeck.bimo

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioManager
import android.media.ToneGenerator
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.util.Log
import com.cyberdeck.deckd.DeckApi
import org.json.JSONObject
import java.util.Locale
import kotlin.concurrent.thread

/**
 * "Hey BIMO": a microphone foreground service that keeps Android's speech recognizer listening. A phrase that starts with
 * the wake word is a command; the wake word alone chimes and takes the next phrase. Routing goes straight to the deck's
 * navigation ("navigate / route / take me / directions to <place>", "stop navigation"); anything else is a conversation
 * with BIMO through the deck (POST /bimo/converse: his brain when reachable, the deck's mind with his personality otherwise,
 * every exchange recorded for his training), spoken by the deck's voice on the display / car - or by this phone when the
 * deck is out of reach.
 */
class BimoVoiceService : Service(), RecognitionListener {
    companion object {
        const val TAG = "BimoVoice"
        const val ACTION_STOP = "com.cyberdeck.bimo.VOICE_STOP"
        private const val CH = "bimo-voice"; private const val NOTE_ID = 7202
        @Volatile var running = false
        @Volatile var status = "off"
        @Volatile var lastHeard = ""
        @Volatile var lastReply = ""
        private val WAKE = listOf("hey bimo", "hey beemo", "hey bemo", "hey bima", "hey bino", "okay bimo", "ok bimo", "bimo", "beemo", "bemo")
        fun start(ctx: Context) = ctx.startForegroundService(Intent(ctx, BimoVoiceService::class.java))
        fun stop(ctx: Context) = ctx.startService(Intent(ctx, BimoVoiceService::class.java).setAction(ACTION_STOP))
    }

    private var sr: SpeechRecognizer? = null
    private var tts: TextToSpeech? = null
    private val main = Handler(Looper.getMainLooper())
    private var awaitingCommand = false
    private var busy = false
    private var restarts = 0

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) { stopSelf(); return START_NOT_STICKY }
        getSystemService(NotificationManager::class.java).createNotificationChannel(NotificationChannel(CH, "Hey BIMO", NotificationManager.IMPORTANCE_LOW))
        val n = note("listening for \"Hey BIMO\"")
        if (Build.VERSION.SDK_INT >= 30) startForeground(NOTE_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE) else startForeground(NOTE_ID, n)
        if (!SpeechRecognizer.isRecognitionAvailable(this)) { setStatus("no speech recognizer on this phone"); stopSelf(); return START_NOT_STICKY }
        running = true
        if (tts == null) tts = TextToSpeech(this) { if (it == TextToSpeech.SUCCESS) tts?.language = Locale.US }
        if (sr == null) { sr = SpeechRecognizer.createSpeechRecognizer(this).also { it.setRecognitionListener(this) }; listen() }
        BimoLink.changed()
        return START_STICKY
    }

    private fun listen() {
        if (!running || busy) return
        val i = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            .putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, false)
            .putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 3)
            .putExtra(RecognizerIntent.EXTRA_CALLING_PACKAGE, packageName)
        runCatching { sr?.startListening(i) }.onFailure { setStatus("recognizer: ${it.message}") }
        setStatus(if (awaitingCommand) "listening for the command..." else "listening for \"Hey BIMO\"")
    }

    private fun again(delayMs: Long) { main.postDelayed({ listen() }, delayMs) }

    override fun onResults(results: Bundle?) {
        val list = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION).orEmpty()
        val heard = list.firstOrNull()?.trim().orEmpty()
        Log.i(TAG, "heard: $list")
        if (heard.isBlank()) { again(200); return }
        val low = heard.lowercase(Locale.US)
        if (awaitingCommand) { awaitingCommand = false; command(heard); return }
        val wake = WAKE.firstOrNull { low.startsWith(it) || low.contains(" $it ") || low.endsWith(" $it") }
        if (wake == null) { again(150); return }
        val rest = low.substringAfter(wake).trim().trimStart(',', '.', '!', ' ')
        if (rest.length < 3) { chime(); awaitingCommand = true; lastHeard = "(wake)"; again(100); return }
        command(rest)
    }

    /** route the spoken command: navigation to the deck's nav, everything else to BIMO */
    private fun command(text: String) {
        lastHeard = text; busy = true; setStatus("heard: $text")
        chime()
        thread(name = "bimo-cmd") {
            val low = text.lowercase(Locale.US)
            val navTo = Regex("""^(?:please\s+)?(?:navigate|route|directions|drive|go|head|take me|get me|bring me)(?:\s+(?:me|us))?(?:\s+(?:to|towards|home))?\s*(.*)$""").find(low)
            val stopNav = Regex("""^(?:stop|cancel|end)\s+(?:the\s+)?(?:navigation|nav|route|routing|directions|trip)""").containsMatchIn(low)
            val home = Regex("""\b(?:take me|go|navigate|drive|route)\s+home\b""").containsMatchIn(low)
            var reply: String
            try {
                reply = when {
                    stopNav -> { val r = DeckApi.post(this, "/nav/stop", JSONObject(), 10000); r.json.optString("message", "navigation stopped") }
                    home -> { val r = DeckApi.post(this, "/action", JSONObject().put("verb", "nav:home"), 15000); r.json.optString("message", "routing home") }
                    navTo != null && navTo.groupValues[1].isNotBlank() -> {
                        val dest = navTo.groupValues[1].trim().trimEnd('.', '!')
                        val r = DeckApi.post(this, "/nav/go", JSONObject().put("to", dest), 25000)
                        r.json.optString("message", r.json.optString("error", "routing to $dest"))
                    }
                    else -> {
                        val r = DeckApi.post(this, "/bimo/converse", JSONObject().put("text", text).put("speak", true).put("surface", "phone"), 150000)
                        if (r.code != 200) "the deck said ${r.code}" else r.json.optString("text", r.json.optString("error", "..."))
                    }
                }
                if (navTo != null || stopNav || home) speak(reply)      // the nav confirmation is short; say it here too
                lastReply = reply
            } catch (e: Exception) {
                reply = "I can't reach the deck right now"; lastReply = reply; speak(reply)
            }
            main.post { setStatus("BIMO: ${reply.take(80)}"); busy = false; again(400) }
        }
    }

    private fun speak(text: String) { runCatching { tts?.speak(text, TextToSpeech.QUEUE_FLUSH, null, "bimo") } }
    private fun chime() { runCatching { ToneGenerator(AudioManager.STREAM_NOTIFICATION, 70).startTone(ToneGenerator.TONE_PROP_ACK, 120) } }

    override fun onError(error: Int) {
        // no match / timeout are the normal idle case; keep listening, back off a little on repeated errors
        restarts++
        again(if (error == SpeechRecognizer.ERROR_NO_MATCH || error == SpeechRecognizer.ERROR_SPEECH_TIMEOUT) 150 else (1000L * (restarts % 5 + 1)))
    }
    override fun onReadyForSpeech(params: Bundle?) { restarts = 0 }
    override fun onBeginningOfSpeech() {}
    override fun onRmsChanged(rmsdB: Float) {}
    override fun onBufferReceived(buffer: ByteArray?) {}
    override fun onEndOfSpeech() {}
    override fun onPartialResults(partialResults: Bundle?) {}
    override fun onEvent(eventType: Int, params: Bundle?) {}

    private fun setStatus(s: String) { status = s; BimoLink.changed(); runCatching { getSystemService(NotificationManager::class.java).notify(NOTE_ID, note(s)) } }

    private fun note(text: String): Notification = Notification.Builder(this, CH)
        .setContentTitle("Hey BIMO").setContentText(text).setSmallIcon(android.R.drawable.ic_btn_speak_now).setOngoing(true)
        .setContentIntent(PendingIntent.getActivity(this, 0, Intent(this, BimoActivity::class.java), PendingIntent.FLAG_IMMUTABLE))
        .addAction(Notification.Action.Builder(null, "Stop", PendingIntent.getService(this, 2, Intent(this, BimoVoiceService::class.java).setAction(ACTION_STOP), PendingIntent.FLAG_IMMUTABLE)).build())
        .build()

    override fun onDestroy() {
        running = false; status = "off"
        main.removeCallbacksAndMessages(null)
        runCatching { sr?.destroy() }; sr = null
        runCatching { tts?.shutdown() }; tts = null
        BimoLink.changed()
        super.onDestroy()
    }
}
