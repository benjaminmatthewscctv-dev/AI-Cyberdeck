package com.guardian.securitycenter

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import kotlin.concurrent.thread

/**
 * Part 3 #1/#3: bank, P2P and retailer notifications → money events. The notification of a bank or payment app
 * ("You sent $250.00 to a new recipient", "Zelle payment to … completed", "Gift card purchase $200") is matched
 * against templates: which app, which kind of event, roughly how much, and whether the recipient is new. What is
 * posted to the node is `{source, app, kind, amount: <bucket>, direction, recipient_new, call_active}` — the amount
 * as a bucket only, never the payee's name, never an account number, never the text.
 *
 * Templates come from `GET /api/f/money/templates` (cached by the Flutter side via "setMoneyTemplates") so the
 * wording can be updated server-side; the bundled defaults below apply until then and whenever the cache is empty.
 */
object MoneyWatch {
    private const val PREFS = "sc_money"

    /** `kinds` maps an event kind to its wording; "transfer_out" / "transfer_in" decide the direction of a transfer. */
    class Template(val pkg: String, val app: String, val source: String, val kinds: Map<String, List<Regex>>, val newRecipient: List<Regex>, val amount: List<Regex>)

    private fun rx(vararg p: String) = p.map { Regex(it, RegexOption.IGNORE_CASE) }
    private val AMOUNT = rx("""(?:\$|USD\s?)\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{2})?""", """(\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{2})?\s?(?:USD|dollars)""")
    private val NEW_RECIPIENT = rx("""\bnew (recipient|payee|contact|person)\b""", """\bfirst (payment|time)\b""", """\bsomeone new\b""", """\badded (a )?(new )?(recipient|payee)\b""", """\brecipient (was )?added\b""")
    private val TRANSFER = rx("""\b(sent|you sent|payment (to|of)|transfer(red)? (to|of)|wire|money sent|paid)\b""", """\bzelle\b.*\b(sent|payment)\b""")
    private val LOGIN = rx("""\b(new (sign-?in|login|device)|signed in|logged in|login (from|on)|verification code)\b""")
    private val GIFT_CARD = rx("""\bgift ?cards?\b""", """\b(apple|itunes|google play|steam|visa|vanilla|amazon) (gift )?card\b""", """\be-?gift\b""")
    private val PURCHASE = rx("""\b(purchase|charged|transaction|spent|debit card)\b""")
    private val INCOMING = rx("""\b(received|deposit(ed)?|you got|paid you|sent you)\b""")

    private fun bank(pkg: String, app: String) = Template(pkg, app, "bank", mapOf("transfer_in" to INCOMING, "transfer_out" to TRANSFER, "login" to LOGIN, "purchase" to PURCHASE), NEW_RECIPIENT, AMOUNT)
    private fun p2p(pkg: String, app: String) = Template(pkg, app, "p2p", mapOf("transfer_in" to INCOMING, "transfer_out" to TRANSFER, "login" to LOGIN), NEW_RECIPIENT, AMOUNT)
    private fun retailer(pkg: String, app: String) = Template(pkg, app, "retailer", mapOf("gift_card" to GIFT_CARD, "purchase" to PURCHASE), emptyList(), AMOUNT)

    /** Bundled defaults: the apps the contract names. */
    val DEFAULTS: List<Template> = listOf(
        bank("com.fifththird.mobilebanking", "Fifth Third"), bank("com.chase.sig.android", "Chase"), bank("com.infonow.bofa", "Bank of America"),
        bank("com.regions.mobbanking", "Regions"), bank("com.redstone.mobile", "Redstone FCU"), bank("com.wf.wellsfargomobile", "Wells Fargo"),
        bank("com.konylabs.capitalone", "Capital One"),
        p2p("com.paypal.android.p2pmobile", "PayPal"), p2p("com.venmo", "Venmo"), p2p("com.squareup.cash", "Cash App"), p2p("com.zellepay.zelle", "Zelle"),
        retailer("com.walmart.android", "Walmart"), retailer("com.target.ui", "Target"), retailer("com.cvs.launchers.cvs", "CVS"),
        retailer("com.walgreens.android.app", "Walgreens"), retailer("com.usablenet.mobile.walgreen", "Walgreens"), retailer("com.kroger.mobile", "Kroger"),
    )

    @Volatile private var cached: List<Template>? = null

    /** The Flutter side hands over the node's reply whole; an unreadable reply leaves the defaults in force. */
    fun setTemplates(ctx: Context, json: String) {
        ctx.getSharedPreferences(PREFS, 0).edit().putString("templates", json).apply()
        cached = null
    }

    fun templates(ctx: Context): List<Template> {
        cached?.let { return it }
        val raw = ctx.getSharedPreferences(PREFS, 0).getString("templates", null)
        val parsed = if (raw.isNullOrBlank()) emptyList() else try { parse(JSONObject(raw)) } catch (_: Exception) { emptyList() }
        // server templates override a default for the same package; defaults fill in the rest
        val byPkg = LinkedHashMap<String, Template>()
        for (t in DEFAULTS) byPkg[t.pkg] = t
        for (t in parsed) byPkg[t.pkg] = t
        return byPkg.values.toList().also { cached = it }
    }

    /**
     * The node's `apps` (or `templates`): a map by package, each `{name, source, amount: regex, recipient_new: [..],
     * transfer_out: [..], transfer_in: [..], login: [..], gift_card: [..], purchase: [..]}`; a list of entries with a
     * `package` works too. Regexes may carry Java inline flags like (?i). An entry with no wording gets the defaults for its source.
     */
    fun parse(j: JSONObject): List<Template> {
        val out = ArrayList<Template>()
        val t = j.opt("apps") ?: j.opt("templates") ?: j.opt("packages") ?: return out
        fun one(pkg: String, v: JSONObject) {
            if (pkg.isEmpty()) return
            val app = v.optString("name", v.optString("app", v.optString("label", pkg)))
            val source = v.optString("source", if (v.has("gift_card")) "retailer" else "bank")
            val kinds = LinkedHashMap<String, List<Regex>>()
            val kindsObj = v.optJSONObject("kinds") ?: v.optJSONObject("kind")
            if (kindsObj != null) for (k in kindsObj.keys()) kinds[k] = regexes(kindsObj.opt(k))
            for (k in listOf("transfer_in", "transfer_out", "transfer", "login", "purchase", "gift_card")) if (v.has(k)) kinds[k] = regexes(v.opt(k))
            if (kinds.isEmpty()) kinds.putAll(when (source) { "retailer" -> mapOf("gift_card" to GIFT_CARD, "purchase" to PURCHASE); "p2p" -> mapOf("transfer_in" to INCOMING, "transfer_out" to TRANSFER, "login" to LOGIN); else -> mapOf("transfer_in" to INCOMING, "transfer_out" to TRANSFER, "login" to LOGIN, "purchase" to PURCHASE) })
            val nr = regexes(v.opt("recipient_new") ?: v.opt("new_recipient")).ifEmpty { NEW_RECIPIENT }
            val am = regexes(v.opt("amount")).ifEmpty { AMOUNT }
            out.add(Template(pkg, app, source, kinds, nr, am))
        }
        if (t is JSONObject) for (pkg in t.keys()) (t.opt(pkg) as? JSONObject)?.let { one(pkg, it) }
        if (t is JSONArray) for (i in 0 until t.length()) (t.opt(i) as? JSONObject)?.let { one(it.optString("package", it.optString("pkg")), it) }
        return out
    }

    private fun regexes(v: Any?): List<Regex> = when (v) {
        is JSONArray -> (0 until v.length()).mapNotNull { i -> v.optString(i).takeIf { it.isNotBlank() } }.mapNotNull { try { Regex(it, RegexOption.IGNORE_CASE) } catch (_: Exception) { null } }
        is String -> try { listOf(Regex(v, RegexOption.IGNORE_CASE)) } catch (_: Exception) { emptyList() }
        else -> emptyList()
    }

    fun watched(ctx: Context, pkg: String): Boolean = templates(ctx).any { it.pkg == pkg }

    /** "under_100", "100_999", "1000_4999", "5000_plus" — the same buckets as the payment pause; null when no amount is in the text. */
    fun bucket(text: String, patterns: List<Regex>): String? {
        for (p in patterns) {
            val m = p.find(text) ?: continue
            val raw = (m.groups.drop(1).firstOrNull { it != null }?.value ?: m.value).replace(Regex("""[^\d]"""), "")
            val v = raw.toLongOrNull() ?: continue
            return when { v < 100 -> "under_100"; v < 1000 -> "100_999"; v < 5000 -> "1000_4999"; else -> "5000_plus" }
        }
        return null
    }

    /** The event for one notification, or null when the text matches nothing a template cares about. Never includes the text. */
    fun event(ctx: Context, pkg: String, text: String): JSONObject? {
        val t = templates(ctx).firstOrNull { it.pkg == pkg } ?: return null
        // gift cards and logins first (their wording is specific), then transfers, then plain purchases
        val order = listOf("gift_card", "login", "transfer_out", "transfer_in", "transfer", "new_recipient", "purchase")
        var kind: String? = null
        for (k in order + t.kinds.keys.filter { it !in order }) { val pats = t.kinds[k] ?: continue; if (pats.any { it.containsMatchIn(text) }) { kind = k; break } }
        kind ?: return null
        var direction: String? = null
        when (kind) {
            "transfer_out" -> { kind = "transfer"; direction = "out" }
            "transfer_in" -> { kind = "transfer"; direction = "in" }
            "transfer" -> direction = if (INCOMING.any { it.containsMatchIn(text) } && !text.contains("you sent", true) && !text.contains("you paid", true)) "in" else "out"
        }
        // an outgoing transfer that also says "you sent" when the "in" wording matched first ("paid you" vs "you paid") is read as out
        if (direction == "in" && (text.contains("you sent", true) || text.contains("you paid", true))) direction = "out"
        val newRecipient = t.newRecipient.any { it.containsMatchIn(text) }
        if (newRecipient && kind == "transfer" && direction != "in") kind = "new_recipient"
        val j = JSONObject().put("source", t.source).put("app", t.app).put("kind", kind)
        bucket(text, t.amount)?.let { j.put("amount_bucket", it) }
        if (direction != null) j.put("direction", direction)
        if (kind != "gift_card" && kind != "login") j.put("recipient_new", newRecipient)
        j.put("call_active", CallActive.now(ctx))
        return j
    }

    /** Called by MessageWatch for a notification from a watched app. Posts in the background; warns locally on an escalation. */
    fun handle(ctx: Context, pkg: String, text: String) {
        val ev = event(ctx, pkg, text) ?: return
        thread {
            try {
                val r = PhoneAlerts.post(ctx, "/api/f/money/event", ev) ?: return@thread
                if (r.optBoolean("escalate") || r.optBoolean("escalated") || r.optInt("score") >= 70) {
                    PhoneAlerts.notify(ctx, ("money" + ev.optString("kind")).hashCode(), "Before this money goes any further",
                        r.optString("message").ifEmpty { r.optString("advice") }.ifEmpty { "Money is leaving to someone new right after a scam warning. Stop, and call someone in your circle before you send anything else." })
                }
            } catch (_: Throwable) { }
        }
    }
}
