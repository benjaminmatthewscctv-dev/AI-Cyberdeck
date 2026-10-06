"""Family safe word — a shared word to prove a caller really is family.

Defends against AI voice-clone calls ("Grandma, it's me, I'm in jail").
The word is stored only as a salted scrypt hash. Verification is rate-limited
per household so it can't be guessed through the app.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import time

MAX_TRIES = 5
WINDOW = 600  # seconds


def _norm(word: str) -> str:
    return re.sub(r"\s+", " ", (word or "").strip().lower())


def _hash(word: str, salt: bytes) -> bytes:
    return hashlib.scrypt(_norm(word).encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)


def strength_issues(word: str) -> list[str]:
    w = _norm(word)
    issues = []
    if len(w) < 6:
        issues.append("Use at least 6 letters.")
    if w in {"password", "family", "safeword", "guardian", "secret", "123456"}:
        issues.append("Pick something only your family would know, not a common word.")
    if len(w.split()) == 1 and len(w) < 10:
        issues.append("Two unrelated words work best, like 'purple tractor'.")
    return issues


def set_word(store, household: str, word: str) -> dict:
    issues = [i for i in strength_issues(word) if "at least" in i or "common" in i]
    if issues:
        return {"ok": False, "issues": issues}
    salt = os.urandom(16)
    store.x("INSERT OR REPLACE INTO safewords(household,salt,hash,set_ts) VALUES(?,?,?,?)",
            (household, salt, _hash(word, salt), int(time.time())))
    store.x("DELETE FROM safeword_attempts WHERE household=?", (household,))
    return {"ok": True, "tips": strength_issues(word)}


def verify(store, household: str, attempt: str) -> dict:
    now = int(time.time())
    store.x("DELETE FROM safeword_attempts WHERE ts<?", (now - WINDOW,))
    tries = store.q("SELECT COUNT(*) n FROM safeword_attempts WHERE household=?", (household,))[0]["n"]
    if tries >= MAX_TRIES:
        return {"match": False, "locked": True,
                "message": "Too many tries. Hang up and call your family member on the number you have saved."}
    row = store.q("SELECT salt, hash FROM safewords WHERE household=?", (household,))
    if not row:
        return {"match": False, "locked": False, "message": "No safe word is set up yet."}
    store.x("INSERT INTO safeword_attempts(household,ts) VALUES(?,?)", (household, now))
    ok = hmac.compare_digest(_hash(attempt, row[0]["salt"]), row[0]["hash"])
    if ok:
        return {"match": True, "locked": False, "message": "That's the right word."}
    return {"match": False, "locked": False,
            "message": "That's not the word. Hang up and call them back on the number you have saved. Don't send money."}


def status(store, household: str) -> dict:
    row = store.q("SELECT set_ts FROM safewords WHERE household=?", (household,))
    return {"set": bool(row), "set_ts": row[0]["set_ts"] if row else None}
