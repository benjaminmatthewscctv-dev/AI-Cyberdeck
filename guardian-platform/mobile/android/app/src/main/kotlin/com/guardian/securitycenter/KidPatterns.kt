package com.guardian.securitycenter

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import kotlin.concurrent.thread

/**
 * Part 3 #25: grooming / exploitation patterns in a child's chat notifications — ONLY when the parent has given
 * `patterns_consent` (mirrored here from the kids profile by the Flutter side via "setKidPatterns", together with
 * the node's pattern list from GET /api/f/kids/patterns). Without the mirror saying "on", [scan] does nothing.
 *
 * What leaves the phone on a hit: `{pattern_ids: [...], app}` — never the text, never the sender. The child sees the
 * calm card; the node tells the parent the category, app and time.
 */
object KidPatterns {
    private const val PREFS = "sc_kidpat"

    class Pattern(val id: String, val category: String, val regexes: List<Regex>)

    private fun rx(vararg p: String) = p.map { Regex(it, RegexOption.IGNORE_CASE) }

    /** Bundled fallback mirroring the contract's KID_PATTERNS, used when the node's list has not arrived yet. */
    val DEFAULTS: List<Pattern> = listOf(
        Pattern("move_private", "move_to_private", rx("""\badd me on (snap(chat)?|discord|telegram|whatsapp|kik|insta(gram)?)\b""", """\blet'?s (talk|chat|move) (somewhere|to something) (private|else)\b""", """\bgo private\b""")),
        Pattern("secrecy", "secrecy", rx("""\bdon'?t tell (your )?(parents|mom|dad|anyone)\b""", """\bour (little )?secret\b""", """\bkeep (this|it) between us\b""")),
        Pattern("photo_request", "photo_request", rx("""\bsend (me )?(a |some )?(pic|pics|picture|photo|selfie|nude)s?\b""", """\bturn on (your )?(camera|cam|video)\b""", """\bshow me (your|more)\b""")),
        Pattern("currency_ask", "currency_or_gift_card", rx("""\b(robux|v-?bucks|primogems|minecoins) (code|codes|gift)\b""", """\bgift ?card (code|number|pin)\b""", """\bread (me )?the code\b""")),
    )

    private fun prefs(ctx: Context) = ctx.getSharedPreferences(PREFS, 0)
    fun consent(ctx: Context): Boolean = prefs(ctx).getBoolean("on", false)

    fun set(ctx: Context, on: Boolean, json: String) {
        prefs(ctx).edit().putBoolean("on", on).putString("patterns", json).apply()
        cached = null
    }

    @Volatile private var cached: List<Pattern>? = null

    fun patterns(ctx: Context): List<Pattern> {
        cached?.let { return it }
        val raw = prefs(ctx).getString("patterns", null)
        val parsed = if (raw.isNullOrBlank()) emptyList() else try { parse(JSONObject(raw)) } catch (_: Exception) { emptyList() }
        return (parsed.ifEmpty { DEFAULTS }).also { cached = it }
    }

    /**
     * `patterns` as a list of {id, category, label, phrases: [plain words]} (the node's shape; phrases are matched as
     * whole words, case-insensitively) or entries with `regexes` (used as given), or a map id → {…} / [regexes].
     */
    fun parse(j: JSONObject): List<Pattern> {
        val out = ArrayList<Pattern>()
        val v = j.opt("patterns") ?: j.opt("items") ?: return out
        fun regs(x: Any?, plain: Boolean): List<Regex> {
            val items = when (x) { is JSONArray -> (0 until x.length()).mapNotNull { i -> x.optString(i).takeIf { it.isNotBlank() } }; is String -> listOf(x); else -> emptyList() }
            return items.mapNotNull { s -> try { Regex(if (plain) "\\b" + Regex.escape(s.trim()) + "\\b" else s, RegexOption.IGNORE_CASE) } catch (_: Exception) { null } }
        }
        fun one(id: String, o: Any?) {
            val r = when (o) {
                is JSONObject -> if (o.has("regexes") || o.has("regex") || o.has("patterns")) regs(o.opt("regexes") ?: o.opt("regex") ?: o.opt("patterns"), false) else regs(o.opt("phrases"), true)
                else -> regs(o, false)
            }
            val cat = (o as? JSONObject)?.optString("category", id) ?: id
            if (id.isNotEmpty() && r.isNotEmpty()) out.add(Pattern(id, cat, r))
        }
        if (v is JSONArray) for (i in 0 until v.length()) { val o = v.optJSONObject(i) ?: continue; one(o.optString("id", o.optString("key")), o) }
        if (v is JSONObject) for (k in v.keys()) one(k, v.opt(k))
        return out
    }

    /** Pattern ids matched in [text] — the only thing about the message that is ever kept or sent. */
    fun match(ctx: Context, text: String): List<String> = patterns(ctx).filter { p -> p.regexes.any { it.containsMatchIn(text) } }.map { it.id }

    /** Called by MessageWatch for a chat notification on a child's phone. Does nothing without consent. */
    fun scan(ctx: Context, app: String, text: String) {
        if (!consent(ctx) || !KidsMode.child(ctx)) return
        val ids = match(ctx, text)
        if (ids.isEmpty()) return
        thread {
            try {
                val r = PhoneAlerts.post(ctx, "/api/f/kids/pattern", JSONObject().put("pattern_ids", JSONArray(ids)).put("app", app))
                val card = r?.optJSONObject("card")
                PhoneAlerts.notify(ctx, ("kidpat$app").hashCode(), card?.optString("title")?.ifEmpty { null } ?: "Something in that chat is a warning sign",
                    "A message in $app used words that people who trick kids use. You are not in trouble. Tap to see what to do.",
                    openKidCard = true, kidCardKind = "pattern", extras = if (card != null) mapOf(PhoneAlerts.EXTRA_KID_CARD_JSON to card.toString()) else emptyMap())
            } catch (_: Throwable) { }
        }
    }
}
