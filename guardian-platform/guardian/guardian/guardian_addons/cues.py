"""Scam-call cue engine.

Watches a rolling transcript of a phone call and emits *cues*: plain-language
warnings the phone shows the person while the call is still happening.

Design rules
- Pure, deterministic, no network. Same engine ships in Dart inside the app so
  the phone works with no signal; the server copy is the reference and is what
  the tests pin down.
- Scores accumulate over the call. A single phrase rarely condemns a call; the
  *combination* (impersonation + urgency + payment) is the signature.
- Every cue carries the words that triggered it, so the person sees *why*.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# --------------------------------------------------------------------------
# Signal table. weight = how much one hit adds. cap = max total from this signal.
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Signal:
    key: str
    label: str            # shown to the person
    advice: str           # what to do about it
    weight: int
    cap: int
    patterns: tuple[str, ...]


SIGNALS: tuple[Signal, ...] = (
    Signal("gov_impersonation", "Claims to be a government agency",
           "The IRS, Social Security and Medicare do not call to demand payment or threaten arrest.",
           25, 25, (
               r"\b(irs|internal revenue)\b", r"\bsocial security (administration|office|number)\b",
               r"\bmedicare\b", r"\b(federal|state) (agent|marshal|court)\b", r"\bwarrant\b",
               r"\bimmigration\b", r"\bdea\b", r"\bhomeland security\b",
           )),
    Signal("bank_impersonation", "Says it is your bank or card company",
           "Hang up and call the number on the back of your card. A real bank never asks you to move money to keep it safe.",
           20, 20, (
               r"\bfraud (department|team|alert)\b", r"\bsuspicious (activity|transaction|charge)\b",
               r"\byour (account|card) (has been|was|is) (compromised|hacked|locked|suspended|frozen)\b",
               r"\bsafe account\b", r"\bsecure your (funds|money|account)\b",
           )),
    Signal("tech_support", "Claims your computer or account has a problem",
           "Microsoft, Apple, Amazon and Norton do not call people about viruses. Do not install anything they ask for.",
           20, 20, (
               r"\b(microsoft|apple|windows|amazon|norton|mcafee|geek squad) (support|technician|security)\b",
               r"\b(virus|malware|hacker)s? (on|in|detected)\b", r"\byour (computer|device|ip address) (has been|is) (infected|hacked|compromised)\b",
               r"\brefund (department|for your subscription)\b", r"\bsubscription (renewal|has been renewed)\b",
           )),
    Signal("remote_access", "Asking to control your computer or phone",
           "Never install remote-control software for a caller. This is how they take your money.",
           35, 35, (
               r"\b(anydesk|teamviewer|ultraviewer|logmein|screen ?share|quick ?assist|remote (access|control|desktop))\b",
               r"\b(download|install) (the|an?|this) (app|program|software|tool)\b",
               r"\bgo to (the|your) (app store|play store)\b", r"\bshare your screen\b",
           )),
    Signal("payment_odd", "Asking for gift cards, crypto or a wire",
           "No legitimate organisation takes payment in gift cards or bitcoin. This is a scam.",
           40, 40, (
               r"\bgift ?cards?\b", r"\b(apple|itunes|google play|steam|target|walmart|amazon) (card|cards)\b",
               r"\bbitcoin\b", r"\bcrypto\b", r"\b(atm|crypto|bitcoin) (machine|kiosk)\b",
               r"\bwire (transfer|the money)\b", r"\bzelle\b", r"\bcash ?app\b", r"\bmoney ?gram\b", r"\bwestern union\b",
               r"\bread (me|us|back) the (numbers|code|card number)\b", r"\bscratch (off|the back)\b",
           )),
    Signal("urgency", "Pressure to act right now",
           "Real problems can wait an hour. Pressure is the tactic. Hang up and think.",
           12, 24, (
               r"\b(right now|immediately|within (the next )?\d+ (minutes|hours)|today only|before (midnight|the end of the day))\b",
               r"\b(final|last) (notice|warning|chance)\b", r"\b(act|respond|pay) (now|fast|quickly)\b",
               r"\byou (must|need to|have to) (act|pay|respond|do this) (now|today|immediately)\b",
           )),
    Signal("threats", "Threatening arrest, fines or cutoff",
           "Government agencies do not threaten arrest over the phone. Police do not take payment to cancel a warrant.",
           25, 25, (
               r"\b(arrest(ed)?|jail|prison|lawsuit|legal action|deport(ed|ation)?)\b",
               r"\b(suspend|cancel|terminate|shut off|disconnect) (your|the) (account|service|benefits|power|electricity|number)\b",
               r"\bpolice (will|are going to|are on their way)\b",
           )),
    Signal("secrecy", "Told to keep this secret or stay on the line",
           "Scammers isolate you. Anyone who says 'don't tell your family' or 'don't hang up' is not on your side.",
           30, 30, (
               r"\bdo(n't| not) (tell|inform|involve|discuss (this|it) with) (anyone|your (family|son|daughter|husband|wife|bank|children))\b",
               r"\b(keep|this is) (this |a )?(confidential|secret|between us)\b", r"\bdo(n't| not) hang up\b",
               # not the ordinary hold message "stay on the line to speak with a representative"
               r"\bstay on the (line|phone)\b(?! (to (speak|be connected|hear)|for the next available))",
               r"\bdo(n't| not) (tell|say anything to) the (bank|teller|cashier)\b",
               r"\bif (they|the bank|the cashier) asks?,? (say|tell them)\b",
           )),
    Signal("credential_request", "Asking for passwords, PINs or codes",
           "Never read a one-time code, PIN or password to a caller. Banks and Apple never ask for them.",
           30, 30, (
               r"\b(one[- ]time|verification|security|authentication|6[- ]digit|six[- ]digit) (code|passcode|pin)\b",
               r"\b(your|the) (password|pin|pin number|passcode|login)\b", r"\bread (me|back) the (code|text|message)\b",
               r"\bsocial security number\b", r"\bmother'?s maiden name\b",
           )),
    Signal("family_emergency", "Family member in trouble and needs money",
           "Hang up and call that family member directly on their own number. Use a family safe word.",
           30, 30, (
               r"\b(grandma|grandpa|nana|papa|mom|dad)\b.*\b(accident|arrested|hospital|jail|trouble|bail)\b",
               r"\b(bail|bond) (money|bondsman)\b", r"\bdo(n't| not) (tell|call) (mom|dad|my parents)\b",
               r"\bmy (voice|nose) (sounds|is) (different|broken)\b",
           )),
    Signal("prize_lure", "You won something but must pay first",
           "You never pay to receive a prize. If you did not enter, you did not win.",
           20, 20, (
               r"\b(you('ve| have)|you are the) (won|winner|been selected)\b", r"\b(sweepstakes|lottery|publishers clearing)\b",
               r"\b(processing|delivery|tax|clearance) fee\b", r"\bclaim your (prize|winnings|reward)\b",
           )),
    # A recording, a robocall menu, or an AI voice agent. Weak on its own (pharmacies and banks use
    # automated calls too): it becomes serious in combination with a scam tactic, see COMBOS.
    Signal("automated_caller", "Sounds like a recording or an AI voice agent",
           "Ask something a script cannot answer, like what you just said. A real company's AI says it is one; "
           "a scammer's ignores you, stalls, or insists it is a person.",
           15, 20, (
               r"\bpress (one|two|three|four|five|six|seven|eight|nine|zero|[0-9])\b",
               r"\bthis is an? (automated|recorded|pre-?recorded) (message|call|notice|alert)\b",
               r"\b(virtual|digital|automated|ai) (assistant|agent|representative)\b",
               r"\bi(?:'m| am) an? (ai|artificial intelligence|automated|virtual)\b",
               r"\bi(?:'m| am) (a real (person|human)|not a (robot|bot|recording|machine|computer))\b",
               r"\bas an ai\b",
               r"\bi apologi[sz]e for (any|the) (confusion|inconvenience)\b",
               r"\bi understand your (concern|concerns|frustration|hesitation)\b",
               r"\bis there anything else i can (help|assist)\b",
               r"\bhow (can|may) i assist you today\b",
               r"\b(stay|remain) on the line to (speak|be connected)\b",
               r"\bto be removed from (our|this) (calling )?list\b",
           )),
    # Written scams (texts, chat apps, email notifications). One hit alone stays "clear": banks and couriers
    # use some of these words too.
    Signal("message_lure", "Wording typical of scam texts and emails",
           "Do not use the link or the number in the message. Open the company's own app or website yourself.",
           15, 30, (
               r"\b(click|tap|follow|use|visit) (on )?(the|this) (link|button)\b",
               r"\bverify your (account|identity|information|details|payment)\b",
               r"\b(package|parcel|delivery|shipment) (is|was|has been|could not be|couldn't be|cannot be) (on hold|held|delayed|returned|undeliverable|delivered due|suspended)\b",
               r"\b(unusual|suspicious) (activity|sign-?in|login|transaction)\b",
               r"\baccount (has been|is|was|will be) (locked|suspended|limited|restricted|disabled|closed)\b",
               r"\b(unpaid|outstanding|overdue) (toll|invoice|balance|fee|fine)s?\b",
               r"\b(update|confirm) your (billing|payment|card|delivery|shipping) (details|information|address|info)\b",
               r"\bfinal (notice|warning|reminder)\b",
               r"\b(redeliver|reschedule (your )?delivery|customs fee|redelivery fee)\b",
           )),
    Signal("callback_number", "Gives a number to call back instead of the official one",
           "Only use phone numbers printed on your card, bill or the official website.",
           10, 10, (
               r"\bcall (me|us) back (at|on)\b", r"\bwrite (down|this number)\b", r"\bcase (number|id) is\b",
               r"\bbadge number\b", r"\breference number is\b",
           )),
)

COMPILED = tuple((s, tuple(re.compile(p, re.I) for p in s.patterns)) for s in SIGNALS)

# Combinations that are near-certain scams even when individual scores are modest.
COMBOS: tuple[tuple[frozenset[str], int, str], ...] = (
    (frozenset({"gov_impersonation", "payment_odd"}), 30, "Government agency asking for gift cards or crypto"),
    (frozenset({"bank_impersonation", "credential_request"}), 30, "Bank asking for your code or PIN"),
    (frozenset({"tech_support", "remote_access"}), 30, "Tech support wanting to control your computer"),
    (frozenset({"urgency", "payment_odd"}), 20, "Pay unusual way, right now"),
    (frozenset({"threats", "payment_odd"}), 25, "Threat plus unusual payment"),
    (frozenset({"secrecy", "payment_odd"}), 25, "Secrecy plus payment"),
    (frozenset({"family_emergency", "payment_odd"}), 25, "Family emergency plus unusual payment"),
    (frozenset({"bank_impersonation", "secrecy"}), 25, "'Bank' telling you not to talk to the bank"),
    # a machine running a scam script: legitimate automated calls do not demand odd payments, codes or threaten
    (frozenset({"automated_caller", "payment_odd"}), 25, "A recording or AI voice asking for gift cards, crypto or a wire"),
    (frozenset({"automated_caller", "threats"}), 25, "A recording or AI voice making threats"),
    (frozenset({"automated_caller", "credential_request"}), 25, "A recording or AI voice asking for codes or passwords"),
    (frozenset({"automated_caller", "gov_impersonation"}), 20, "A recording or AI voice claiming to be the government"),
    (frozenset({"automated_caller", "remote_access"}), 25, "A recording or AI voice asking to control your device"),
)
REPEAT_MIN_WORDS = 7
REPEAT_EVIDENCE = "said the same sentence twice, word for word"

LEVELS = ((0, "clear", "Nothing concerning so far"),
          (25, "caution", "Some warning signs. Stay alert."),
          (50, "warning", "This has the marks of a scam."),
          (75, "danger", "This is a scam. Hang up."))


@dataclass
class Cue:
    key: str
    label: str
    advice: str
    evidence: str
    weight: int

    def as_dict(self) -> dict:
        return {"key": self.key, "label": self.label, "advice": self.advice,
                "evidence": self.evidence, "weight": self.weight}


@dataclass
class CallState:
    """Rolling state for one call. Feed it transcript chunks as they arrive."""
    score: int = 0
    hits: dict[str, int] = field(default_factory=dict)      # signal key -> accumulated points
    seen: set[str] = field(default_factory=set)             # dedupe evidence
    cues: list[Cue] = field(default_factory=list)
    combos: list[str] = field(default_factory=list)
    transcript: list[str] = field(default_factory=list)
    repeats: dict[str, int] = field(default_factory=dict)   # normalised chunk -> times heard

    @property
    def level(self) -> str:
        return level_for(self.score)

    @property
    def summary(self) -> str:
        for threshold, name, text in reversed(LEVELS):
            if self.score >= threshold:
                return text
        return LEVELS[0][2]

    def feed(self, text: str) -> list[Cue]:
        """Add a transcript chunk. Returns only the *new* cues from this chunk."""
        text = " ".join(text.split())
        if not text:
            return []
        self.transcript.append(text)
        new: list[Cue] = []
        # a script or an AI agent repeats itself word for word; people rephrase
        norm = " ".join(re.sub(r"[^a-z0-9 ]", "", text.lower()).split())
        if len(norm.split(" ")) >= REPEAT_MIN_WORDS:
            self.repeats[norm] = self.repeats.get(norm, 0) + 1
            if self.repeats[norm] == 2:
                self._add("automated_caller", REPEAT_EVIDENCE, new)
        for sig, regs in COMPILED:
            for reg in (*regs, *EXTRA.get(sig.key, ())):
                m = reg.search(text)
                if m:
                    self._add(sig.key, m.group(0).lower(), new)
        self._finish(new)
        return new

    def _add(self, key: str, evidence: str, new: list[Cue]) -> Cue | None:
        """Add evidence for one signal, within its cap. Returns the cue, or None when nothing was added."""
        sig = next((s for s in SIGNALS if s.key == key), None)
        if sig is None or (key, evidence) in self.seen or evidence in MUTED:
            return None
        self.seen.add((key, evidence))
        add = min(sig.weight, sig.cap - self.hits.get(key, 0))
        if add <= 0:
            return None
        self.hits[key] = self.hits.get(key, 0) + add
        cue = Cue(sig.key, sig.label, sig.advice, evidence, add)
        self.cues.append(cue)
        new.append(cue)
        return cue

    def mark(self, key: str, evidence: str) -> list[Cue]:
        """Evidence that does not come from the words themselves, e.g. the person reports that the caller
        ignored a simple off-script question (the robot check in listen-along)."""
        new: list[Cue] = []
        self._add(key, evidence, new)
        self._finish(new)
        return new

    def _finish(self, new: list[Cue]) -> None:
        # combinations
        present = set(self.hits)
        for keys, bonus, label in COMBOS:
            if keys <= present and label not in self.combos:
                self.combos.append(label)
                cue = Cue("combo", label, "Two scam tactics together. Hang up now.", " + ".join(sorted(keys)), bonus)
                self.cues.append(cue)
                new.append(cue)
        self.score = min(100, sum(self.hits.values()) + sum(b for k, b, l in COMBOS if l in self.combos))

    def snapshot(self) -> dict:
        return {"score": self.score, "level": self.level, "summary": self.summary,
                "cues": [c.as_dict() for c in self.cues],
                "signals": sorted(self.hits)}


# Patterns learned by tactics training and approved by a person (guardian_addons/tactics.py). They only add
# evidence to an existing signal (same label, weight and cap), so they can never outweigh the reviewed table.
EXTRA: dict[str, list] = {}

# Matched phrases a person marked as a false alarm (guardian_addons/corrections.py). An exact matched phrase
# stops counting as evidence; nothing wider.
MUTED: set[str] = set()


def set_muted(phrases) -> None:
    MUTED.clear()
    MUTED.update(" ".join(str(p).lower().split()) for p in phrases)


def set_extra(patterns) -> None:
    """patterns: iterable of (signal_key, regex). Unknown signals and bad regexes are ignored."""
    keys = {s.key for s in SIGNALS}
    fresh: dict[str, list] = {}
    for key, pat in patterns:
        if key in keys:
            try:
                fresh.setdefault(key, []).append(re.compile(pat, re.I))
            except re.error:
                continue
    EXTRA.clear()
    EXTRA.update(fresh)


def level_for(score: int) -> str:
    name = LEVELS[0][1]
    for threshold, n, _ in LEVELS:
        if score >= threshold:
            name = n
    return name


def analyze(text: str) -> dict:
    """One-shot analysis of a whole transcript."""
    st = CallState()
    st.feed(text)
    return st.snapshot()
