package com.cyberdeck.deckd

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.location.Location
import android.location.LocationListener
import android.location.LocationManager
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import androidx.core.app.NotificationCompat
import org.json.JSONObject
import java.util.concurrent.Executors
import kotlin.math.roundToInt

/**
 * Phone sensors -> the cyberdeck. A foreground service (so Android keeps it alive with the screen off) that streams the phone's
 * GPS position with speed and bearing, the compass heading, and the barometer to the cyberdeck app on the Pi, several times a
 * second, as POST /phone/sensors with the deck token. The deck uses it as a position source when its own receiver has no fix,
 * and for a heading while stopped, which no GPS can give. The same loop watches the deck's radar: an alert becomes a phone
 * notification with sound, cleared when the alert ends.
 *
 * Uses the platform LocationManager (no Play Services dependency, works on every build of Android 8+); the GPS provider at its
 * fastest, which is 1 Hz on most phones - the deck's own receiver runs at 5 Hz, the phone fills in when that one has no sky.
 */
class PhoneSensorsService : Service(), LocationListener, SensorEventListener {
    private val io = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())
    private var heading = Double.NaN; private var pressure = Double.NaN; private var last: Location? = null
    private var sent = 0; private var failed = 0; private var lastAlert = ""; private var lastPost = 0L; private var lastFixTime = 0L
    private val rotation = FloatArray(9); private val orientation = FloatArray(3)

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CH, "Phone sensors to the deck", NotificationManager.IMPORTANCE_LOW))
        nm.createNotificationChannel(NotificationChannel(CH_ALERT, "Radar alerts", NotificationManager.IMPORTANCE_HIGH).apply { enableVibration(true) })
        val n = note("starting")
        if (Build.VERSION.SDK_INT >= 29) startForeground(NOTE_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION) else startForeground(NOTE_ID, n)
        val lm = getSystemService(LocationManager::class.java)
        if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED) {
            runCatching { lm.requestLocationUpdates(LocationManager.GPS_PROVIDER, 200L, 0f, this, Looper.getMainLooper()) }
            runCatching { lm.requestLocationUpdates(LocationManager.NETWORK_PROVIDER, 2000L, 0f, this, Looper.getMainLooper()) }
        }
        val sm = getSystemService(SensorManager::class.java)
        sm.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR)?.let { sm.registerListener(this, it, SensorManager.SENSOR_DELAY_UI) }
        sm.getDefaultSensor(Sensor.TYPE_PRESSURE)?.let { sm.registerListener(this, it, SensorManager.SENSOR_DELAY_NORMAL) }
        main.post(tick)
        running = true
    }

    private val tick = object : Runnable {
        override fun run() {
            // position every 200 ms when there is a fresh fix (the deck interpolates); the radar check rides along every 2 s
            val now = System.currentTimeMillis(); val loc = last
            if (loc != null && now - loc.time < 5000 && loc.time != lastFixTime && now - lastPost >= 150) { lastPost = now; lastFixTime = loc.time; post(loc) }
            if (now / 2000 != (now - 500) / 2000) io.execute { watchRadar() }
            main.postDelayed(this, 500)
        }
    }

    private fun post(loc: Location) {
        val body = JSONObject().apply {
            put("t", loc.time / 1000.0); put("lat", loc.latitude); put("lon", loc.longitude); put("acc", loc.accuracy.toDouble())
            if (loc.hasAltitude()) put("alt", loc.altitude)
            if (loc.hasSpeed()) put("speed_mps", loc.speed.toDouble())
            if (loc.hasBearing()) put("bearing", loc.bearing.toDouble())
            if (!heading.isNaN()) put("heading", heading)
            if (!pressure.isNaN()) put("pressure_hpa", pressure)
            put("provider", loc.provider ?: "")
        }
        io.execute {
            // the Bluetooth link first when it is up (no network needed, lowest latency); HTTP otherwise
            val r = if (BtLink.connected && BtLink.sendSensors(JSONObject(body.toString()))) DeckApi.Reply(200, "bt") else runCatching { DeckApi.phoneSensors(this, body) }.getOrNull()
            if (r != null && r.code == 200) sent++ else failed++
            if ((sent + failed) % 25 == 0) main.post { getSystemService(NotificationManager::class.java).notify(NOTE_ID, note(status())) }
        }
    }

    private fun watchRadar() {
        val s = runCatching { DeckApi.state(this) }.getOrNull() ?: return
        val radar = s.optJSONObject("radar") ?: return
        val alert = radar.optString("alert", ""); val band = radar.optString("band", ""); val strength = radar.optInt("strength", 0)
        if (alert != lastAlert) {
            val nm = getSystemService(NotificationManager::class.java)
            if (alert.isNotBlank()) nm.notify(ALERT_ID, NotificationCompat.Builder(this, CH_ALERT)
                .setSmallIcon(android.R.drawable.ic_dialog_alert).setContentTitle("Rad: $alert").setContentText("${band.ifBlank { "untuned" }}  $strength%")
                .setPriority(NotificationCompat.PRIORITY_HIGH).setCategory(NotificationCompat.CATEGORY_ALARM).setOnlyAlertOnce(false)
                .setContentIntent(PendingIntent.getActivity(this, 0, Intent(this, DeckActivity::class.java), PendingIntent.FLAG_IMMUTABLE)).build())
            else nm.cancel(ALERT_ID)
            lastAlert = alert
        }
    }

    private fun status(): String {
        val l = last
        val fix = if (l == null) "no fix yet" else "%.5f, %.5f  %d mph".format(l.latitude, l.longitude, (l.speed * 2.23694).roundToInt())
        return "$fix  ·  sent $sent" + (if (failed > 0) "  failed $failed" else "") + (if (!heading.isNaN()) "  ·  heading ${heading.roundToInt()}" else "")
    }

    private fun note(text: String): Notification = NotificationCompat.Builder(this, CH)
        .setSmallIcon(android.R.drawable.ic_menu_mylocation).setContentTitle("Phone sensors to the deck").setContentText(text).setOngoing(true)
        .setContentIntent(PendingIntent.getActivity(this, 0, Intent(this, HomeActivity::class.java), PendingIntent.FLAG_IMMUTABLE))
        .addAction(0, "Stop", PendingIntent.getService(this, 1, Intent(this, PhoneSensorsService::class.java).setAction(ACTION_STOP), PendingIntent.FLAG_IMMUTABLE)).build()

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) { stopSelf(); return START_NOT_STICKY }
        return START_STICKY
    }

    override fun onLocationChanged(location: Location) { if (location.provider == LocationManager.GPS_PROVIDER || last == null || System.currentTimeMillis() - (last?.time ?: 0) > 5000) last = location }

    override fun onSensorChanged(e: SensorEvent) {
        when (e.sensor.type) {
            Sensor.TYPE_ROTATION_VECTOR -> {
                SensorManager.getRotationMatrixFromVector(rotation, e.values); SensorManager.getOrientation(rotation, orientation)
                heading = ((Math.toDegrees(orientation[0].toDouble()) + 360.0) % 360.0)
            }
            Sensor.TYPE_PRESSURE -> pressure = e.values[0].toDouble()
        }
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {}

    override fun onDestroy() {
        running = false
        runCatching { getSystemService(LocationManager::class.java).removeUpdates(this) }
        runCatching { getSystemService(SensorManager::class.java).unregisterListener(this) }
        main.removeCallbacks(tick); io.shutdown()
        getSystemService(NotificationManager::class.java).cancel(ALERT_ID)
        super.onDestroy()
    }

    companion object {
        const val CH = "phone-sensors"; const val CH_ALERT = "radar-alerts"; const val NOTE_ID = 7101; const val ALERT_ID = 7102
        const val ACTION_STOP = "com.cyberdeck.deckd.PHONE_SENSORS_STOP"
        @Volatile var running = false

        fun hasPermission(ctx: Context) = ctx.checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED

        /** Start the service when location is granted and the user has it switched on (prefs "phone_sensors"). */
        fun startIfAllowed(ctx: Context) {
            if (!hasPermission(ctx) || !ctx.getSharedPreferences("deckhub", 0).getBoolean("phone_sensors", true)) return
            ctx.startForegroundService(Intent(ctx, PhoneSensorsService::class.java))
        }

        fun stop(ctx: Context) = ctx.stopService(Intent(ctx, PhoneSensorsService::class.java))
    }
}
