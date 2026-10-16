"""Weekly local scam brief — 'what's hitting Huntsville / Alabama this week'.

Sources:
  1. Guardian's own detections, counted by region and category only. A category
     appears only if at least K separate devices hit it (k-anonymity), so a brief
     can never point at one household.
  2. Optional public alert feed (RSS) — set ALERT_FEED_URL, e.g. the FTC consumer
     alerts feed or your state AG's. Titles only.
The AI node writes it in plain English; without the AI node a template is used.
"""
from __future__ import annotations

import datetime as dt
import os
import re
import time
import xml.etree.ElementTree as ET

import httpx

from . import docs

K = 5
LABELS = {
    "toll_smishing": "fake unpaid-toll texts", "delivery_smishing": "fake package delivery texts",
    "tech_support": "fake tech-support pop-ups and calls", "gift_card": "gift card payment demands",
    "account_takeover": "requests for login or verification codes", "impersonation": "people posing as government or companies",
    "family_emergency": "'family member in trouble' calls", "job_scam": "too-good-to-be-true job offers",
    "prize": "fake prizes and refunds", "payment_scam": "pressure to pay by Zelle, Cash App or crypto",
    "marketplace_scam": "fake Marketplace sellers", "rental_scam": "fake rental listings",
    "callback_scam": "one-ring callback calls", "phishing": "fake sign-in pages",
}
TIPS = {
    "toll_smishing": "Toll agencies don't text payment links. Check your account on the official site.",
    "delivery_smishing": "Track packages only in the carrier's own app or site.",
    "tech_support": "Real companies never put a phone number in a pop-up. Close the browser.",
    "gift_card": "Gift cards are for gifts. Anyone demanding payment in them is a scammer.",
    "account_takeover": "Never read a code sent to your phone to anyone who calls you.",
    "family_emergency": "Ask for your family safe word, then call them back on their usual number.",
}


def week_key(t: float | None = None) -> str:
    d = dt.date.fromtimestamp(t or time.time())
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def regional_trends(store, region: str, days: int = 7) -> list[dict]:
    since = int(time.time()) - days * 86400
    rows = store.q("""SELECT category, COUNT(*) n, COUNT(DISTINCT device) devices FROM checks
                      WHERE region=? AND ts>=? AND score>=40 AND category NOT IN ('none','')
                      GROUP BY category HAVING devices>=? ORDER BY n DESC LIMIT 5""", (region, since, K))
    return [{"category": r["category"], "label": LABELS.get(r["category"], r["category"].replace("_", " ")),
             "count": r["n"]} for r in rows]


async def feed_titles(url: str | None = None, limit: int = 4) -> list[str]:
    url = url or os.getenv("ALERT_FEED_URL", "")
    if not url:
        return []
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=True) as c:
            r = await c.get(url, headers={"user-agent": "Guardian-Security-Center"})
        root = ET.fromstring(r.content)
    except (httpx.HTTPError, ET.ParseError):
        return []
    titles = [re.sub(r"\s+", " ", (i.findtext("title") or "")).strip() for i in root.iter("item")]
    return [t for t in titles if t][:limit]


def template(region: str, trends: list[dict], titles: list[str], lead: str | None = None) -> str:
    """`lead` is a seasonal line that goes first (tax scams January–April, from docs.season())."""
    if not trends and not titles:
        quiet = (f"Quiet week around {region}. Nothing new stood out. "
                 "Reminder: no real company will ask for gift cards, codes, or secrecy.")
        return f"{lead}\n{quiet}" if lead else quiet
    lines = ([lead] if lead else []) + [f"This week around {region}:"]
    for t in trends[:3]:
        tip = TIPS.get(t["category"], "If something feels rushed or secret, stop and check with someone.")
        lines.append(f"• More {t['label']} than usual. {tip}")
    for title in titles[:2]:
        lines.append(f"• In the news: {title}")
    return "\n".join(lines)


async def build_brief(store, ai, region: str, force: bool = False) -> dict:
    wk = week_key()
    if not force:
        r = store.q("SELECT body FROM briefs WHERE region=? AND week=?", (region, wk))
        if r:
            return {"region": region, "week": wk, "body": r[0]["body"], "cached": True}
    trends = regional_trends(store, region)
    titles = await feed_titles()
    lead = docs.season()["lead"]  # January–April: tax scams go first
    body = None
    if ai and (trends or titles):
        facts = "\n".join(([f"- season: {lead}"] if lead else []) +
                          [f"- local trend: {t['label']} ({t['count']} checks)" for t in trends] +
                          [f"- public alert headline: {t}" for t in titles])
        body = await ai.write(f"Write this week's scam brief for people in {region}: at most 3 bullet points, "
                              "each one sentence on what's happening and one on what to do. Under 90 words. "
                              "Use only the facts given." + (" Lead with the season note." if lead else ""), facts)
        if body and lead and "tax" not in body.lower():
            body = f"{lead}\n{body}"
    body = body or template(region, trends, titles, lead)
    try:                                     # once a quarter: "time for a family drill" (people.py decides when)
        from . import people as _people
        reminder = _people.drill_reminder(store, "home")
        if reminder:
            body = f"{body}\n{reminder}"
    except Exception:  # noqa: BLE001 - the brief never fails over an extra line
        pass
    store.x("INSERT OR REPLACE INTO briefs(region,week,body) VALUES(?,?,?)", (region, wk, body))
    return {"region": region, "week": wk, "body": body, "cached": False, "trends": trends}
