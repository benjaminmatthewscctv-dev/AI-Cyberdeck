package com.guardian.securitycenter

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioManager
import android.media.MediaPlayer
import java.io.File

/**
 * Part 3 #9: plays a shared voicemail recording through the loudspeaker so the listen-along recogniser (microphone
 * only, by design) can hear it. The file lives in this app's cache (MainActivity copied it); nothing is uploaded.
 */
object VoicemailPlayer {
    private var player: MediaPlayer? = null

    @Synchronized
    fun play(ctx: Context, path: String): Boolean {
        stop()
        val f = File(path)
        if (!f.exists() || !f.canonicalPath.startsWith(ctx.cacheDir.canonicalPath)) return false
        return try {
            val am = ctx.getSystemService(AudioManager::class.java)
            try { am?.isSpeakerphoneOn = true } catch (_: Exception) { }
            val p = MediaPlayer()
            p.setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
            p.setDataSource(f.absolutePath)
            p.setOnCompletionListener { stop() }
            p.prepare()
            p.start()
            player = p
            true
        } catch (_: Exception) { stop(); false }
    }

    @Synchronized
    fun stop() {
        try { player?.stop() } catch (_: Exception) { }
        try { player?.release() } catch (_: Exception) { }
        player = null
    }
}
