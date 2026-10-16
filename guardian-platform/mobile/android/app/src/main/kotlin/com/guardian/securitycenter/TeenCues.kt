package com.guardian.securitycenter

import android.content.Context

/**
 * Part 3 #24: the teen cue pack. Cues.kt is generated from the node's cues.py and must not be edited, so the teen
 * signals live here and are merged into a Cues.Result when the phone's member type (mirrored by the Flutter side
 * in shared_preferences "member_type") is `teen` or `child`. Same shape as Cues.Signal; the tag is "teen".
 */
object TeenCues {
    private fun rx(p: String) = Regex(p, RegexOption.IGNORE_CASE)

    val signals: List<Cues.Signal> = listOf(
        Cues.Signal("teen_fake_job", "A job offer that is too easy", "Real employers never ask you to deposit a check and send money back, and never hire by text in one message.", 25, 25, listOf(
            rx("""\bhiring immediately\b"""), rx("""\$\s?\d{3,4}\s?(/|a|per) ?week\b.*\bpart[- ]time\b"""), rx("""\bpart[- ]time\b.*\$\s?\d{3,4}\s?(/|a|per) ?week\b"""),
            rx("""\bmystery shopper\b"""), rx("""\bdeposit (this|the) check\b"""), rx("""\bpersonal assistant (needed|wanted)\b"""), rx("""\bno experience (needed|required)\b.*\$"""))),
        Cues.Signal("teen_apartment", "Deposit before you have seen the place", "Never send a deposit or an application fee for an apartment you have not seen in person.", 25, 25, listOf(
            rx("""\b(deposit|first month|application fee)\b.*\b(before|to) (view|see|tour|hold)\b"""), rx("""\b(hold|reserve) (the|this) (apartment|unit|room)\b.*\b(deposit|fee|zelle|cash ?app)\b"""),
            rx("""\bI'?m (out of (town|state|the country)|overseas|deployed)\b.*\b(keys|apartment|rent)\b"""))),
        Cues.Signal("teen_crypto_mentor", "A crypto 'mentor' or 'signals' offer", "Nobody with a real way to make money gives it away to strangers online. The gains are fake; the deposit is not.", 25, 25, listOf(
            rx("""\bcrypto (mentor|coach|signals?)\b"""), rx("""\b(guaranteed|daily) (profit|returns?)\b"""), rx("""\bI (made|turned) \$?\d[\d,]* (in|into) \$?\d[\d,]*\b"""),
            rx("""\b(forex|bitcoin|crypto) (trading|investment) (group|signals|mentor)\b"""))),
        Cues.Signal("teen_age_verify", "Asking for a card to 'verify your age'", "Age checks never need a credit or debit card number. This is how the card gets stolen.", 30, 30, listOf(
            rx("""\bverify your age\b.*\b(card|credit|debit)\b"""), rx("""\b(card|credit|debit)\b.*\bverify your age\b"""), rx("""\bage verification\b.*\b(card|payment)\b"""))),
        Cues.Signal("teen_free_followers", "Free followers, likes or coins", "Free followers and free coins take your password or your card. Real growth is slow.", 20, 20, listOf(
            rx("""\bfree (followers|likes|subs|subscribers|coins|diamonds|gems)\b"""), rx("""\b(followers|likes) generator\b"""), rx("""\bverify (your )?account to (get|claim|receive)\b"""))),
    )

    /** `teen` or `child` from the mirrored member type, or child mode on this phone. */
    fun applies(ctx: Context): Boolean {
        val t = ctx.getSharedPreferences("FlutterSharedPreferences", 0).getString("flutter.member_type", "") ?: ""
        return t == "teen" || t == "child" || KidsMode.child(ctx)
    }

    /** Score [text] with the teen pack alone. */
    fun score(text: String, muted: Set<String> = emptySet()): Cues.Result {
        val t = text.trim().replace(Regex("\\s+"), " ")
        var total = 0
        val keys = ArrayList<String>(); val labels = ArrayList<String>(); val evidence = ArrayList<String>(); var advice = ""
        for (s in signals) {
            var got = 0; val seen = HashSet<String>()
            for (p in s.patterns) {
                val e = (p.find(t) ?: continue).value.lowercase()
                if (e in muted || !seen.add(e)) continue
                val add = minOf(s.weight, s.cap - got)
                if (add <= 0) break
                got += add; evidence.add(e)
            }
            if (got > 0) { total += got; keys.add(s.key); labels.add(s.label); if (advice.isEmpty()) advice = s.advice }
        }
        return Cues.Result(minOf(100, total), keys, labels, evidence, advice)
    }

    /** The general cues plus the teen pack, as one result. */
    fun merge(base: Cues.Result, teen: Cues.Result): Cues.Result = Cues.Result(
        minOf(100, base.score + teen.score), base.keys + teen.keys, base.labels + teen.labels, base.evidence + teen.evidence,
        base.advice.ifEmpty { teen.advice })
}
