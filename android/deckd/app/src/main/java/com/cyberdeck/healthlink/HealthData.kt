package com.cyberdeck.healthlink

import android.content.Context
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.HealthConnectFeatures
import androidx.health.connect.client.changes.DeletionChange
import androidx.health.connect.client.changes.UpsertionChange
import androidx.health.connect.client.permission.HealthPermission
import androidx.health.connect.client.records.BodyTemperatureRecord
import androidx.health.connect.client.records.ExerciseSessionRecord
import androidx.health.connect.client.records.HeartRateRecord
import androidx.health.connect.client.records.HeartRateVariabilityRmssdRecord
import androidx.health.connect.client.records.OxygenSaturationRecord
import androidx.health.connect.client.records.Record
import androidx.health.connect.client.records.RespiratoryRateRecord
import androidx.health.connect.client.records.RestingHeartRateRecord
import androidx.health.connect.client.records.SleepSessionRecord
import androidx.health.connect.client.records.StepsRecord
import androidx.health.connect.client.records.metadata.Metadata
import androidx.health.connect.client.request.ChangesTokenRequest
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.time.TimeRangeFilter
import org.json.JSONObject
import java.time.Duration
import java.time.Instant
import kotlin.reflect.KClass

/**
 * What Health Link reads from Health Connect, and how each record becomes the flat, timestamped items health-ingest stores.
 * Every item carries the record id (so a record deleted in Health Connect can be deleted on the deck too), its time in UTC
 * milliseconds, the app that wrote it and the device that measured it.
 */
object HealthData {
    const val PROVIDER = "com.google.android.apps.healthdata"

    val types: Set<KClass<out Record>> = setOf(
        HeartRateRecord::class, RestingHeartRateRecord::class, HeartRateVariabilityRmssdRecord::class,
        RespiratoryRateRecord::class, OxygenSaturationRecord::class, BodyTemperatureRecord::class,
        SleepSessionRecord::class, StepsRecord::class, ExerciseSessionRecord::class,
    )

    val readPermissions: Set<String> = types.map { HealthPermission.getReadPermission(it) }.toSet()
    val extraPermissions: Set<String> = setOf(
        HealthPermission.PERMISSION_READ_HEALTH_DATA_IN_BACKGROUND,
        HealthPermission.PERMISSION_READ_HEALTH_DATA_HISTORY,
    )

    fun sdkStatus(context: Context): Int = HealthConnectClient.getSdkStatus(context, PROVIDER)
    fun client(context: Context): HealthConnectClient = HealthConnectClient.getOrCreate(context)

    suspend fun backgroundAvailable(c: HealthConnectClient): Boolean =
        c.features.getFeatureStatus(HealthConnectFeatures.FEATURE_READ_HEALTH_DATA_IN_BACKGROUND) ==
            HealthConnectFeatures.FEATURE_STATUS_AVAILABLE

    suspend fun historyAvailable(c: HealthConnectClient): Boolean =
        c.features.getFeatureStatus(HealthConnectFeatures.FEATURE_READ_HEALTH_DATA_HISTORY) ==
            HealthConnectFeatures.FEATURE_STATUS_AVAILABLE

    /** Types we may read right now (the user can grant some and not others). */
    fun grantedTypes(granted: Set<String>): Set<KClass<out Record>> =
        types.filter { HealthPermission.getReadPermission(it) in granted }.toSet()

    // ------------------------------------------------------------------ reading
    /** A changes token for [kinds]: from now on, getChanges() returns what is added, changed or deleted. */
    suspend fun changesToken(c: HealthConnectClient, kinds: Set<KClass<out Record>>): String =
        c.getChangesToken(ChangesTokenRequest(recordTypes = kinds))

    /** Everything of [kinds] between [from] and [to] (the first sync). */
    suspend fun readRange(c: HealthConnectClient, kinds: Set<KClass<out Record>>, from: Instant, to: Instant, sink: (JSONObject) -> Unit) {
        for (k in kinds) {
            var page: String? = null
            do {
                val r = c.readRecords(ReadRecordsRequest(recordType = k, timeRangeFilter = TimeRangeFilter.between(from, to),
                                                         pageSize = 5000, pageToken = page))
                r.records.forEach { rec -> items(rec).forEach(sink) }
                page = r.pageToken
            } while (page != null)
        }
    }

    class Changes(val token: String, val expired: Boolean)

    /** What changed since [token]: upserted records become items, deleted ones "deleted" items. */
    suspend fun readChanges(c: HealthConnectClient, token: String, sink: (JSONObject) -> Unit): Changes {
        var t = token
        while (true) {
            val r = c.getChanges(t)
            if (r.changesTokenExpired) return Changes(t, true)
            for (ch in r.changes) when (ch) {
                is UpsertionChange -> items(ch.record).forEach(sink)
                is DeletionChange -> sink(JSONObject().put("type", "deleted").put("id", ch.recordId))
            }
            t = r.nextChangesToken
            if (!r.hasMore) return Changes(t, false)
        }
    }

    // ------------------------------------------------------------------ records -> items
    private fun base(type: String, m: Metadata): JSONObject = JSONObject().apply {
        put("type", type); put("id", m.id); put("src", m.dataOrigin.packageName)
        m.device?.let { d -> listOfNotNull(d.manufacturer, d.model).joinToString(" ").takeIf { it.isNotBlank() }?.let { put("dev", it) } }
    }

    private fun at(o: JSONObject, t: Instant) = o.put("t", t.toEpochMilli())
    private fun span(o: JSONObject, a: Instant, b: Instant) = o.put("start", a.toEpochMilli()).put("end", b.toEpochMilli())

    private val sleepStages = mapOf(
        SleepSessionRecord.STAGE_TYPE_AWAKE to "awake", SleepSessionRecord.STAGE_TYPE_SLEEPING to "sleeping",
        SleepSessionRecord.STAGE_TYPE_OUT_OF_BED to "out_of_bed", SleepSessionRecord.STAGE_TYPE_LIGHT to "light",
        SleepSessionRecord.STAGE_TYPE_DEEP to "deep", SleepSessionRecord.STAGE_TYPE_REM to "rem",
        SleepSessionRecord.STAGE_TYPE_AWAKE_IN_BED to "awake_in_bed", SleepSessionRecord.STAGE_TYPE_UNKNOWN to "unknown",
    )

    fun items(r: Record): List<JSONObject> = when (r) {
        is HeartRateRecord -> r.samples.map { at(base("heart_rate", r.metadata), it.time).put("v", it.beatsPerMinute) }
        is RestingHeartRateRecord -> listOf(at(base("resting_heart_rate", r.metadata), r.time).put("v", r.beatsPerMinute))
        is HeartRateVariabilityRmssdRecord -> listOf(at(base("hrv_rmssd", r.metadata), r.time).put("v", r.heartRateVariabilityMillis))
        is RespiratoryRateRecord -> listOf(at(base("respiratory_rate", r.metadata), r.time).put("v", r.rate))
        is OxygenSaturationRecord -> listOf(at(base("spo2", r.metadata), r.time).put("v", r.percentage.value))
        is BodyTemperatureRecord -> listOf(at(base("body_temperature", r.metadata), r.time).put("v", r.temperature.inCelsius))
        is StepsRecord -> listOf(span(base("steps", r.metadata), r.startTime, r.endTime).put("v", r.count))
        is ExerciseSessionRecord -> listOf(span(base("exercise", r.metadata), r.startTime, r.endTime).put("v", r.exerciseType)
                                               .put("x", JSONObject().put("title", r.title ?: "")))
        is SleepSessionRecord -> listOf(span(base("sleep_session", r.metadata), r.startTime, r.endTime)
                                            .put("v", Duration.between(r.startTime, r.endTime).toMinutes())) +
            r.stages.map { s ->
                span(base("sleep_stage", r.metadata), s.startTime, s.endTime).put("v", s.stage)
                    .put("x", JSONObject().put("stage", sleepStages[s.stage] ?: "unknown"))
            }
        else -> emptyList()
    }
}
