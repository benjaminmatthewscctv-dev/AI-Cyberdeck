package com.cyberdeck.bimo

import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.BatteryManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.BufferedWriter
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.net.InetSocketAddress
import java.net.Socket
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.concurrent.thread
import kotlin.math.sqrt

/**
 * This phone as a node on the display's hub bus (TCP 5834, JSON lines, role "phone"): its GPS as a position source (src "phone",
 * the display's GPS view can pick it over the deck's receivers), compass / accelerometer / barometer / light / battery as
 * telemetry once a second, and three controls the display can flip: ROUTE VIA DECK, AUDIO TO DISPLAY, MIRROR. A ctrl from the
 * display arrives on onControl (the service acts on it). Via the Pi the same connection is relayed to the display.
 */
class BimoHub(private val ctx: Context, private val host: String, private val onStatus: (String) -> Unit,
              private val onControl: (String, Int) -> Unit) : SensorEventListener, LocationListener {
    private val stop = AtomicBoolean(false)
    private val sm = ctx.getSystemService(Context.SENSOR_SERVICE) as SensorManager
    private val lm = ctx.getSystemService(Context.LOCATION_SERVICE) as LocationManager
    @Volatile private var accel = 0f; @Volatile private var pressure = 0f; @Volatile private var light = -1f; @Volatile private var heading = -1f
    private val rotation = FloatArray(9); private val orientation = FloatArray(3)
    @Volatile private var loc: Location? = null
    private val utc = SimpleDateFormat("HH:mm:ss", Locale.US).apply { timeZone = TimeZone.getTimeZone("UTC") }
    @Volatile var connected = false
    @Volatile private var writer: BufferedWriter? = null
    /** the controls' current values as the display should show them */
    @Volatile var states: Map<String, Int> = emptyMap()

    fun start() {
        for (t in intArrayOf(Sensor.TYPE_ACCELEROMETER, Sensor.TYPE_ROTATION_VECTOR, Sensor.TYPE_PRESSURE, Sensor.TYPE_LIGHT))
            sm.getDefaultSensor(t)?.let { sm.registerListener(this, it, SensorManager.SENSOR_DELAY_UI) }
        Handler(Looper.getMainLooper()).post {
            try { lm.requestLocationUpdates(LocationManager.GPS_PROVIDER, 1000L, 0f, this) } catch (e: Exception) { Log.w("BimoHub", "gps: $e") }
        }
        thread(name = "bimo-hub") { loop() }
    }
    fun stop() { stop.set(true); sm.unregisterListener(this); try { lm.removeUpdates(this) } catch (_: Exception) {} }

    /** Tell the display a control's state (after the phone changed it itself). */
    fun state(id: String, v: Int) { states = states + (id to v); runCatching { send(JSONObject().put("t", "state").put("id", id).put("v", v)) } }
    fun view(name: String) { runCatching { send(JSONObject().put("t", "view").put("name", name)) } }
    /** the display's audio output: 0 auto, 1 its speaker, 2 the car line-out (3.5 mm) - saved on the display */
    fun audioOut(mode: Int) { runCatching { send(JSONObject().put("t", "audio").put("out", mode)) } }

    @Synchronized private fun send(j: JSONObject) { writer?.let { it.write(j.toString()); it.write("\n"); it.flush() } }

    override fun onSensorChanged(e: SensorEvent) {
        when (e.sensor.type) {
            Sensor.TYPE_ACCELEROMETER -> accel = sqrt(e.values[0] * e.values[0] + e.values[1] * e.values[1] + e.values[2] * e.values[2])
            Sensor.TYPE_ROTATION_VECTOR -> {
                SensorManager.getRotationMatrixFromVector(rotation, e.values); SensorManager.getOrientation(rotation, orientation)
                heading = ((Math.toDegrees(orientation[0].toDouble()) + 360.0) % 360.0).toFloat()
            }
            Sensor.TYPE_PRESSURE -> pressure = e.values[0]
            Sensor.TYPE_LIGHT -> light = e.values[0]
        }
    }
    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {}
    override fun onLocationChanged(l: Location) { loc = l }
    @Deprecated("Deprecated in Java") override fun onStatusChanged(provider: String?, status: Int, extras: Bundle?) {}
    override fun onProviderEnabled(provider: String) {}
    override fun onProviderDisabled(provider: String) {}

    private fun battery(): Pair<Int, Boolean> {
        val i = ctx.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED)) ?: return Pair(-1, false)
        val lvl = i.getIntExtra(BatteryManager.EXTRA_LEVEL, -1); val scale = i.getIntExtra(BatteryManager.EXTRA_SCALE, 100)
        val st = i.getIntExtra(BatteryManager.EXTRA_STATUS, -1)
        return Pair(if (lvl >= 0) lvl * 100 / scale else -1, st == BatteryManager.BATTERY_STATUS_CHARGING || st == BatteryManager.BATTERY_STATUS_FULL)
    }

    private fun item(k: String, label: String, v: Double, u: String, min: Double? = null, max: Double? = null): JSONObject {
        val j = JSONObject().put("k", k).put("label", label).put("v", Math.round(v * 100.0) / 100.0).put("u", u)
        if (min != null) j.put("min", min)
        if (max != null) j.put("max", max)
        return j
    }

    private fun controls(): JSONObject = JSONObject().put("t", "controls").put("items", JSONArray()
        .put(JSONObject().put("id", "route").put("label", "VIA DECK").put("kind", "toggle").put("group", "Phone").put("color", "info").put("v", states["route"] ?: 0))
        .put(JSONObject().put("id", "audio").put("label", "AUDIO TO DISPLAY").put("kind", "toggle").put("group", "Phone").put("color", "accent").put("v", states["audio"] ?: 0))
        .put(JSONObject().put("id", "mirror").put("label", "MIRROR").put("kind", "toggle").put("group", "Phone").put("color", "accent").put("v", states["mirror"] ?: 0)))

    private fun loop() {
        while (!stop.get()) {
            var s: Socket? = null
            try {
                s = Socket(); s.tcpNoDelay = true; s.connect(InetSocketAddress(host, BimoProto.PORT_HUB), 5000)
                val w = BufferedWriter(OutputStreamWriter(s.getOutputStream())); writer = w
                send(JSONObject().put("t", "hello").put("name", Build.MODEL).put("role", "phone").put("ver", "2.8"))
                send(controls())
                connected = true; onStatus("sensors -> $host")
                val sock = s
                thread(name = "bimo-hub-rx") {
                    try {
                        val r = BufferedReader(InputStreamReader(sock.getInputStream()))
                        while (!stop.get()) {
                            val line = r.readLine() ?: break
                            val j = runCatching { JSONObject(line) }.getOrNull() ?: continue
                            if (j.optString("t") == "ctrl") onControl(j.optString("id"), j.optInt("v", 0))
                        }
                    } catch (_: Exception) {}
                    try { sock.close() } catch (_: Exception) {}
                }
                while (!stop.get() && !s.isClosed) {
                    val (bat, chg) = battery()
                    val items = JSONArray()
                        .put(item("batt", "Battery", bat.toDouble(), "%", 0.0, 100.0))
                        .put(item("chg", "Charging", if (chg) 1.0 else 0.0, ""))
                        .put(item("accel", "Accel", accel.toDouble(), "m/s2", 0.0, 30.0))
                        .put(item("jack", "3.5mm jack", if (BimoLink.headsetPlugged) 1.0 else 0.0, ""))
                    if (heading >= 0) items.put(item("hdg", "Compass", heading.toDouble(), "deg", 0.0, 360.0))
                    if (pressure > 0) items.put(item("baro", "Pressure", pressure.toDouble(), "hPa"))
                    if (light >= 0) items.put(item("light", "Light", light.toDouble(), "lx"))
                    send(JSONObject().put("t", "telemetry").put("items", items))
                    val l = loc
                    if (l != null && System.currentTimeMillis() - l.time < 10000) {
                        val g = JSONObject().put("t", "gps").put("src", "phone").put("fix", 1).put("recv", Build.MODEL)
                            .put("lat", l.latitude).put("lon", l.longitude).put("mph", l.speed * 2.23694).put("acc", l.accuracy.toDouble())
                            .put("utc", utc.format(Date(l.time))).put("sats", l.extras?.getInt("satellites", 0) ?: 0)
                        if (l.hasAltitude()) g.put("alt", l.altitude)
                        if (l.hasBearing()) g.put("course", l.bearing.toDouble())
                        if (heading >= 0) g.put("hdg", heading.toDouble())
                        send(g)
                    } else send(JSONObject().put("t", "gps").put("src", "phone").put("fix", 0).put("recv", Build.MODEL))
                    Thread.sleep(1000)
                }
            } catch (e: Exception) {
                Log.i("BimoHub", "hub: $e"); if (!stop.get()) onStatus("sensor link: ${e.message}")
                try { Thread.sleep(2000) } catch (_: InterruptedException) {}
            } finally { connected = false; writer = null; try { s?.close() } catch (_: Exception) {} }
        }
        onStatus("sensors off")
    }
}
