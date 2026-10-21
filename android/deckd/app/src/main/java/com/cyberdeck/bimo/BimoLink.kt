package com.cyberdeck.bimo

import android.content.Context
import android.media.AudioManager
import com.cyberdeck.deckd.DeckApi
import org.json.JSONObject
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetSocketAddress
import java.net.NetworkInterface

/**
 * Settings and live state of the phone's link to the BIMO display, shared by the screen, the service and the hub.
 *
 * Target: "display" talks to the display itself (its wifi / the BIMO-DECK network, found by its beacon or typed);
 *         "deck" talks to the cyberdeck Pi, which relays mirror, hub and audio to the display and mixes the audio with its own
 *         voice (pi/cyberdeck/display_audio.py). The display can flip this too: it sends ctrl "route" over the hub.
 * Audio:  "auto" streams the phone's media to the display until a 3.5 mm jack is plugged in - then the phone plays through the
 *         jack into the car and the display stream stops; unplug and it comes back. "display" / "phone" force one or the other.
 */
object BimoLink {
    const val PREFS = "bimo"
    @Volatile var status = "idle"
    @Volatile var mirrorStatus = ""; @Volatile var audioStatus = ""; @Volatile var hubStatus = ""
    @Volatile var headsetPlugged = false
    @Volatile var resolvedHost = ""
    @Volatile var running = false
    var onChange: (() -> Unit)? = null
    fun changed() { onChange?.invoke() }

    fun target(ctx: Context) = ctx.getSharedPreferences(PREFS, 0).getString("target", "display") ?: "display"
    fun setTarget(ctx: Context, t: String) { ctx.getSharedPreferences(PREFS, 0).edit().putString("target", t).apply(); changed() }
    fun displayHost(ctx: Context) = ctx.getSharedPreferences(PREFS, 0).getString("display_host", "") ?: ""
    fun setDisplayHost(ctx: Context, h: String) = ctx.getSharedPreferences(PREFS, 0).edit().putString("display_host", h.trim()).apply()
    fun audioRoute(ctx: Context) = ctx.getSharedPreferences(PREFS, 0).getString("audio_route", "auto") ?: "auto"
    fun setAudioRoute(ctx: Context, r: String) { ctx.getSharedPreferences(PREFS, 0).edit().putString("audio_route", r).apply(); changed() }
    fun want(ctx: Context, what: String, def: Boolean = true) = ctx.getSharedPreferences(PREFS, 0).getBoolean("want_$what", def)
    fun setWant(ctx: Context, what: String, on: Boolean) { ctx.getSharedPreferences(PREFS, 0).edit().putBoolean("want_$what", on).apply(); changed() }
    fun width(ctx: Context) = ctx.getSharedPreferences(PREFS, 0).getInt("width", 720)
    fun fps(ctx: Context) = ctx.getSharedPreferences(PREFS, 0).getInt("fps", 12)
    fun quality(ctx: Context) = ctx.getSharedPreferences(PREFS, 0).getInt("quality", 60)

    /** Should the phone's media go to the display right now? */
    fun audioToDisplay(ctx: Context): Boolean = when (audioRoute(ctx)) {
        "display" -> true
        "phone" -> false
        else -> !headsetPlugged
    }

    /** The host the links use: the display, or the Pi (the deck's own address, which also relays over Tailscale). */
    fun hostFor(ctx: Context): String = if (target(ctx) == "deck") DeckApi.host(ctx) else displayHost(ctx)

    fun refreshHeadset(ctx: Context) {
        val am = ctx.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        headsetPlugged = am.getDevices(AudioManager.GET_DEVICES_OUTPUTS).any {
            it.type == android.media.AudioDeviceInfo.TYPE_WIRED_HEADPHONES || it.type == android.media.AudioDeviceInfo.TYPE_WIRED_HEADSET ||
            it.type == android.media.AudioDeviceInfo.TYPE_LINE_ANALOG || it.type == android.media.AudioDeviceInfo.TYPE_USB_HEADSET
        }
    }

    /** The display's beacon on UDP 5832: {"bimo":"display","ip":..}. Blocks up to timeoutMs. */
    fun discover(timeoutMs: Int = 8000): String? = try {
        DatagramSocket(null).use { s ->
            s.reuseAddress = true; s.bind(InetSocketAddress(BimoProto.PORT_BEACON)); s.soTimeout = timeoutMs
            val buf = ByteArray(1024); val p = DatagramPacket(buf, buf.size)
            s.receive(p)
            JSONObject(String(p.data, 0, p.length)).optString("ip", p.address.hostAddress)
        }
    } catch (e: Exception) { null }

    /** This phone's addresses (a 192.168.43.x / 10.x on wlan0 while the hotspot is on means the phone is the car's network). */
    fun ownAddresses(): List<String> = try {
        NetworkInterface.getNetworkInterfaces().toList().filter { it.isUp && !it.isLoopback }
            .flatMap { ni -> ni.inetAddresses.toList().filter { it.hostAddress?.contains(':') == false }.map { "${ni.name} ${it.hostAddress}" } }
    } catch (e: Exception) { emptyList() }
}
