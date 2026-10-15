"""The deck's conversations feed BIMO - the household companion whose model and personality the deck's ASK AI shares.

config.yaml "bimo:":  brain_url (his brain on his Pi, e.g. http://100.81.177.23:8092), feed: true, log: a local JSONL copy.
After every answered ask, record() appends {"t","where","speaker","user","assistant"} to the local log and POSTs the same to
his brain's /deck/exchange, which puts both turns into his conversation memory and his dataset (~/bimo/data/deck_exchanges.jsonl
on his Pi). Nothing is sent while feed is off or brain_url is empty; a failed post is counted under bimo.* in the live state.
"""
import json, os, threading, time, urllib.request


def exchange(user, assistant, speaker="", where="deck", t=None):
    return {"t": float(t or time.time()), "where": where, "speaker": speaker, "user": str(user).strip()[:2000], "assistant": str(assistant).strip()[:4000]}


class BimoFeed:
    def __init__(self, cfg, state):
        self.cfg = cfg; self.state = state; self.lock = threading.Lock()

    def _c(self): return self.cfg.get("bimo") or {}
    def enabled(self): return bool(self._c().get("feed", True)) and bool(str(self._c().get("brain_url") or ""))

    def record(self, user, assistant, speaker="", where="deck"):
        """non-blocking: the local line is written now, the post to his brain runs in the background"""
        if not str(user).strip() or not str(assistant).strip() or str(assistant).startswith(("The model server is offline", "Model error")): return None
        row = exchange(user, assistant, speaker, where)
        path = os.path.expanduser(str(self._c().get("log") or "~/deck-data/bimo_exchanges.jsonl"))
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with self.lock, open(path, "a", encoding="utf-8") as f: f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as e: self.state.set("bimo.error", "log: %s" % e)
        if self.enabled(): threading.Thread(target=self._post, args=(row,), daemon=True).start()
        return row

    def _post(self, row):
        url = str(self._c().get("brain_url")).rstrip("/") + "/deck/exchange"
        try:
            headers = {"Content-Type": "application/json"}
            if self._c().get("token"): headers["X-BiMo-Token"] = str(self._c()["token"])     # a device token from his webguard (issue('deck', days)); lives in the UNO Q's override config
            req = urllib.request.Request(url, data=json.dumps(row).encode(), headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=8) as r: d = json.loads(r.read() or b"{}")
            self.state.set("bimo.fed", int(self.state.get("bimo.fed") or 0) + 1); self.state.set("bimo.turns", d.get("turns")); self.state.set("bimo.error", "")
            self.state.set("bimo.at", time.time())
        except Exception as e:
            self.state.set("bimo.failed", int(self.state.get("bimo.failed") or 0) + 1); self.state.set("bimo.error", str(e)[:80])
