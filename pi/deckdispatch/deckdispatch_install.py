#!/usr/bin/env python3
"""deckdispatch_install.py - put the deck's own Dispatcher in place. Run ON THE PI, parked:

    python3 deckdispatch_install.py --check     # say what would change, write nothing
    python3 deckdispatch_install.py             # patch + write the service file (each patched file is backed up first)
    systemctl --user daemon-reload && systemctl --user enable --now deckdispatch
    systemctl --user restart cyberdeck          # the radio's send endpoint and the dictation endpoint live in the deck app
    (restart ~/bimo/deck_agent.py the usual way: the dash display's DISPATCH tab talks through it)

It edits two deployed files by exact text; if any anchor is missing or appears twice, NOTHING is written. Running it
twice is safe: a patched file is left alone.

    ~/cyberdeck/cyberdeck.py    POST /radio/send {text}: a LoRa text through the DeckLink L1 the app already holds open
                                (MSG, then the radio's ok / ack / fail); POST /dispatch/listen: speech -> text only
    ~/bimo/deck_agent.py        the display's DISPATCH tab: pushes the dispatcher's newest tasks ({"t":"tasks"}), takes
                                dispatch_new / dispatch_act commands and the "dispatch" voice take
    ~/.config/systemd/user/deckdispatch.service
"""
import argparse
import os
import shutil
import sys

TAG = ".bak-dispatch-1128"

RADIO_METHODS = '''    def _radio_event(self, d):
        """LoRa text traffic as the radio reports it: the ok that names our message's seq, the peer's ack or the fail, and
        texts that arrive (kept for send_text; the newest arrival is state radio.*)"""
        evs = self.__dict__.setdefault("_radio_events", [])
        evs.append(d); del evs[:-60]
        if d.get("ev") == "msg":
            self.state.update("radio", {"last_from": d.get("name") or d.get("src"), "last_text": str(d.get("text") or "")[:200], "last_t": d.get("rx")})

    def send_text(self, text, wait=25.0):
        """a text to the paired radio: MSG <text>, then its ok (our seq) and the other radio's ack, or the fail -> dict"""
        text = " ".join(str(text or "").split())[:200]
        if not text: return {"ok": False, "error": "nothing to send"}
        if self.ser is None: return {"ok": False, "error": "the LoRa radio (DeckLink L1) is not on USB"}
        with self.__dict__.setdefault("_send_lock", threading.Lock()):
            t0 = time.time(); seq = None
            self.send("MSG " + text)
            while time.time() - t0 < wait:
                for e in list(self.__dict__.get("_radio_events") or []):
                    if float(e.get("rx") or 0) < t0: continue
                    ev = e.get("ev")
                    if ev == "err" and seq is None and str(e.get("cmd") or "MSG").upper() == "MSG":
                        return {"ok": False, "error": "radio: %s" % (e.get("msg") or e.get("err") or "refused"), "sent": text}
                    if ev == "ok" and str(e.get("cmd") or "").upper() == "MSG" and seq is None: seq = e.get("seq")
                    elif seq is not None and e.get("seq") == seq and ev == "ack":
                        return {"ok": True, "delivered": True, "to": e.get("name") or e.get("src"), "rssi_there": e.get("rssi_there"), "sent": text}
                    elif seq is not None and e.get("seq") == seq and ev == "fail":
                        return {"ok": False, "delivered": False, "error": "sent, but the other radio did not acknowledge after %s tries" % e.get("tries"), "sent": text}
                time.sleep(0.1)
        return {"ok": False, "error": "no answer from the radio" if seq is None else "sent, but no acknowledgement within %d s" % wait, "sent": text}

'''

APP = [
    ("    def handle_json(self, d):\n        now = time.time()\n        ev = d.get(\"ev\") or d.get(\"t\")\n",
     RADIO_METHODS +
     "    def handle_json(self, d):\n        now = time.time()\n        ev = d.get(\"ev\") or d.get(\"t\")\n"
     "        if ev in (\"ok\", \"ack\", \"fail\", \"err\", \"msg\"): self._radio_event(dict(d, rx=now))   # LoRa text traffic (send_text, /radio/send)\n"),
    ('                if self.path.startswith("/nav/listen"):',
     '                if self.path.startswith("/dispatch/listen"):                   # a request read aloud for the DISPATCH tab: speech -> text, nothing else\n'
     '                    if not self._local_or_token(): return self._json(401, {"error": "dictation is local to the deck (or X-Deck-Token)"})\n'
     '                    heard = deck.voice.transcribe(raw, 16000); deck.state.set("voice.status", "idle")\n'
     '                    return self._json(200, {"ok": bool(heard), "heard": heard, "error": "" if heard else str(deck.state.get("voice.error") or "I could not make out any words")[:80]})\n'
     '                if self.path.startswith("/nav/listen"):'),
    ('                if self.path.startswith("/nav/stop"): m = deck.nav.stop(); deck.toast(m);',
     '                if self.path.startswith("/radio/send"):                       # {text}: a LoRa text to the paired radio (deckdispatch\'s lora_send)\n'
     '                    if not self._local_or_token(): return self._json(401, {"error": "the radio is local to the deck (or X-Deck-Token)"})\n'
     '                    return self._json(200, deck.tracker.send_text(body.get("text")))\n'
     '                if self.path.startswith("/nav/stop"): m = deck.nav.stop(); deck.toast(m);'),
]

AGENT = [
    ("    def on_control(cid, v):\n",
     "    DISPATCH = os.environ.get(\"DECKDISPATCH\", \"http://127.0.0.1:8145\")   # the deck's own dispatcher (deckdispatch.py)\n"
     "    dictated = [\"\"]; tasks_t = [0.0]; tasks_sent = [0.0]; tasks_last = [None]\n\n"
     "    def on_control(cid, v):\n"),
    ('        elif cid.startswith("tab_") or cid == "page_next":\n',
     '        elif cid == "dispatch_new":                             # the DISPATCH tab: a request, typed or read aloud -> the deck\'s dispatcher\n'
     '            text = str(v or "").strip()\n'
     '            if dictated[0] and text and dictated[0].startswith(text[:80]): text = dictated[0]   # an older display firmware holds 90 characters of a longer dictation\n'
     '            dictated[0] = ""\n'
     '            if text:\n'
     '                try: r = http_json(DISPATCH + "/api/dispatch", {"text": text, "source": "display"}, timeout=6); hub.log("dispatch: %s %s" % (r.get("id"), text[:60]))\n'
     '                except Exception as e: hub.log("dispatch: %s" % e, "warn")  # noqa\n'
     '                tasks_t[0] = 0.0\n'
     '        elif cid == "dispatch_act":                             # "approve t-1a2b3c" | "deny t-1a2b3c" | "cancel t-1a2b3c"\n'
     '            act, _, tid = str(v or "").strip().partition(" ")\n'
     '            if act in ("approve", "deny", "cancel") and tid.strip():\n'
     '                try: http_json(DISPATCH + "/api/dispatch/" + act, {"id": tid.strip()}, timeout=6); hub.log("dispatch: %s %s" % (act, tid.strip()))\n'
     '                except Exception as e: hub.log("dispatch %s: %s" % (act, e), "warn")  # noqa\n'
     '                tasks_t[0] = 0.0\n'
     '        elif cid.startswith("tab_") or cid == "page_next":\n'),
    ('            nav_take = " for=nav" in hdr + " "',
     '            disp_take = " for=dispatch" in hdr + " "           # the DISPATCH tab\'s SPEAK: a request read aloud; the driver sends it\n'
     '            nav_take = " for=nav" in hdr + " "'),
    ("            if nav_take:\n",
     "            if disp_take:\n"
     "                if len(pcm) < 16000: hub.send({\"t\": \"heard\", \"for\": \"dispatch\", \"ok\": False, \"text\": \"\", \"msg\": \"I heard nothing\"}); return\n"
     "                req = urllib.request.Request(args.hub + \"/dispatch/listen\", data=bytes(pcm), headers={\"Content-Type\": \"audio/pcm\"}, method=\"POST\")\n"
     "                with urllib.request.urlopen(req, timeout=100) as r: res = json.loads(r.read().decode() or \"{}\")\n"
     "                heard = str(res.get(\"heard\") or \"\").strip(); dictated[0] = heard\n"
     "                hub.send({\"t\": \"heard\", \"for\": \"dispatch\", \"ok\": bool(heard), \"text\": heard[:250], \"msg\": \"\" if heard else str(res.get(\"error\") or \"I could not make out any words\")[:130]})\n"
     "                hub.log(\"voice dispatch: heard %r\" % heard[:80])\n"
     "                return\n"
     "            if nav_take:\n"),
    ('            if "nav_take" in locals() and nav_take: hub.send(',
     '            if "disp_take" in locals() and disp_take: hub.send({"t": "heard", "for": "dispatch", "ok": False, "text": "", "msg": "the deck could not do that: %s" % str(e)[:80]})\n'
     '            elif "nav_take" in locals() and nav_take: hub.send('),
    ("        # ---- driving directions, when they change (and every 10 s), and road ahead every 2 s\n",
     "        # ---- the DISPATCH tab: the deck dispatcher's newest tasks, when they change (and every 10 s)\n"
     "        if now - tasks_t[0] > 1.5:\n"
     "            tasks_t[0] = now\n"
     "            try:\n"
     "                ds = (http_json(DISPATCH + \"/api/state\", timeout=2) or {}).get(\"dispatch\") or {}\n"
     "                code = {\"queued\": \"wait\", \"running\": \"run\", \"needs_approval\": \"ask\", \"done\": \"done\", \"failed\": \"fail\", \"cancelled\": \"stop\"}\n"
     "                items = [{\"id\": str(t.get(\"id\") or \"\")[:11], \"s\": code.get(t.get(\"state\"), \"wait\"), \"x\": str(t.get(\"text\") or \"\")[:63],\n"
     "                          \"m\": str((t.get(\"result\") if t.get(\"state\") == \"done\" else t.get(\"error\") if t.get(\"state\") == \"failed\" else \"\") or t.get(\"status\") or \"\")[:119]}\n"
     "                         for t in (ds.get(\"tasks\") or [])[:6]]\n"
     "                tm = {\"t\": \"tasks\", \"brain\": \"home\" if ds.get(\"home\") else \"local\", \"online\": 1 if ds.get(\"home\") else 0,   # which model a request would get right now\n"
     "                      \"n\": int(ds.get(\"total\") or len(items)), \"items\": items}\n"
     "            except Exception: tm = None                             # noqa - no dispatcher running: the tab says so by itself\n"
     "            if tm is not None and (tm != tasks_last[0] or now - tasks_sent[0] > 10): tasks_last[0] = tm; tasks_sent[0] = now; hub.send(tm)\n\n"
     "        # ---- driving directions, when they change (and every 10 s), and road ahead every 2 s\n"),
]

UNIT = """[Unit]
Description=deckdispatch - the cyberdeck's own Dispatcher (agents with full control of the deck)
After=network-online.target deckrouter.service

[Service]
ExecStart=/usr/bin/python3 %h/deckdispatch/deckdispatch.py
Restart=always
RestartSec=5
Nice=5

[Install]
WantedBy=default.target
"""

FILES = [("cyberdeck.py", "~/cyberdeck/cyberdeck.py", APP, "def send_text(self, text"),
         ("deck_agent.py", "~/bimo/deck_agent.py", AGENT, 'cid == "dispatch_new"')]


def patch(text, edits, name):
    problems = []
    for i, (old, _new) in enumerate(edits, 1):
        n = text.count(old)
        if n != 1: problems.append("%s: anchor %d found %d times: %r" % (name, i, n, old[:70]))
    if problems: return None, problems
    for old, new in edits: text = text.replace(old, new, 1)
    return text, []


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="write nothing")
    ap.add_argument("--cyberdeck", default="~/cyberdeck/cyberdeck.py"); ap.add_argument("--deck-agent", default="~/bimo/deck_agent.py")
    ap.add_argument("--unit", default="~/.config/systemd/user/deckdispatch.service")
    a = ap.parse_args()
    paths = {"cyberdeck.py": a.cyberdeck, "deck_agent.py": a.deck_agent}
    todo, bad = [], []
    for name, _default, edits, marker in FILES:
        p = os.path.expanduser(paths[name])
        try:
            with open(p, encoding="utf-8") as f: text = f.read()
        except OSError as e: bad.append("%s: %s" % (p, e)); continue
        if marker in text: print("%-14s already patched: %s" % (name, p)); continue
        new, problems = patch(text, edits, name)
        if problems: bad.extend(problems); continue
        todo.append((name, p, new, len(edits)))
    if bad:
        print("NOTHING WRITTEN:"); [print("  " + b) for b in bad]; return 2
    for name, p, new, n in todo:
        if a.check: print("%-14s would apply %d edits: %s" % (name, n, p)); continue
        if not os.path.exists(p + TAG): shutil.copy2(p, p + TAG)
        tmp = p + ".tmp-dispatch"
        with open(tmp, "w", encoding="utf-8", newline="") as f: f.write(new)
        shutil.copymode(p, tmp); os.replace(tmp, p)
        print("%-14s patched (%d edits), backup %s" % (name, n, p + TAG))
    u = os.path.expanduser(a.unit)
    same = os.path.exists(u) and open(u, encoding="utf-8").read() == UNIT
    if same: print("%-14s already in place: %s" % ("service", u))
    elif a.check: print("%-14s would be written: %s" % ("service", u))
    else:
        os.makedirs(os.path.dirname(u), exist_ok=True)
        with open(u, "w", encoding="utf-8", newline="") as f: f.write(UNIT)
        print("%-14s written: %s" % ("service", u))
    return 0


if __name__ == "__main__":
    sys.exit(main())
