"""Guardian desktop sentinel.

    python -m sentinel link --server https://your-box --password <admin>   mint an agent token, fetch the analysis key
    python -m sentinel run                                                  start watching (shadow by default)
    python -m sentinel status                                               baseline + last sessions
    python -m sentinel mode enforce|shadow
    python -m sentinel test-session                                         feed a synthetic scam and show what would be sent

Runs as the logged-in user (no admin needed). Windows: put a shortcut to `pythonw -m sentinel run`
in shell:startup, or register a scheduled task at logon. Everything lives in ~/.guardian-agent/.
"""
from __future__ import annotations

import argparse
import json
import logging
import queue
import sys
import time
from collections import deque
from pathlib import Path

from . import capture, collector
from .baseline import Baseline
from .config import HOME, Config
from .rules import RuleState
from .session import Session, Submitter, build_submission

log = logging.getLogger("sentinel")


class Agent:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.baseline = Baseline.load(HOME / "baseline.json", cfg.learn_days)
        self.rules = RuleState(self.baseline)
        self.submitter = Submitter(cfg, HOME)
        self.session: Session | None = None
        self.inbox: "queue.Queue[dict]" = queue.Queue()
        self.procs = collector.ProcessWatcher()
        self.feed = collector.NavFeed(cfg.listen_port, self.inbox.put, cfg.hook_secret)
        self._last_clip: str | None = None
        self._last_save = time.time()
        # the last few minutes of context, so a session that opens on the download still contains
        # the search that led there. Kept in memory only, never written while no session is open.
        self.recent: deque[dict] = deque(maxlen=60)

    # ---------------------------------------------------------------- core
    def handle(self, ev: dict) -> None:
        events, trigger = self.rules.evaluate(ev)
        for a in self.baseline.observe(events[0] if events else ev):
            e2, t2 = self.rules.evaluate(a)
            events += e2
            trigger = trigger or t2
        now = float(ev.get("t", time.time()))
        if trigger and not self.session:
            self.session = Session(opened=now)
            log.info("session opened by %s (%s)", ev.get("kind"), events[0].get("rule") if events else "anomaly")
            for old in list(self.recent):
                if now - float(old.get("t", now)) <= 15 * 60:
                    self.session.add(old)
            self.session.opened = min([now] + [float(e.get("t", now)) for e in self.session.events])
            self.recent.clear()
        if self.session:
            for e in events:
                self.session.add(e)
            if trigger == "danger" and not self.session.danger:
                self.session.danger = True
                log.warning("DANGER: money site opened during remote control")
            if self.cfg.capture_pixels and self.session.capture is None:
                for e in events:
                    title = self.rules.capture_candidate(e)
                    if title:
                        time.sleep(1.5)                       # let the window paint
                        self.session.capture = capture.window_shot(title, pid=e.get("pid"))
                        break
        else:
            for e in events:
                if e.get("kind") in ("search", "nav", "download", "process", "field_focus", "window"):
                    self.recent.append(e)

    def tick(self) -> None:
        now = time.time()
        for ev in self.procs.poll():
            self.handle(ev)
        for pid in list(self.rules.remote_pids):
            if pid not in self.procs.known:
                self.rules.note_exit(pid)
                if self.session:
                    self.session.add({"t": now, "kind": "remote_session", "state": "end", "tool": self.rules.remote_pids.get(pid, {}).get("name", "")})
        while not self.inbox.empty():
            self.handle(self.inbox.get_nowait())
        if self.session:
            c = collector.clipboard_class()
            if c and c != self._last_clip:
                self.handle({"t": now, "kind": "clipboard", "kind2": c})
            self._last_clip = c
            if self.session.quiet_for(now) > self.cfg.quiet_close_s:
                self.close_session()
        if now - self._last_save > 300:
            self.baseline.save(HOME / "baseline.json")
            self._last_save = now
            self.submitter.flush_spool()

    def close_session(self) -> dict | None:
        if not self.session:
            return None
        sub = build_submission(self.cfg, self.session)
        self.session = None
        r = self.submitter.submit(sub)
        log.info("session closed: score %s tags %s -> %s", sub.score, sub.tags, r)
        return r

    def run(self) -> None:
        self.feed.start()
        if self.cfg.enforce and not self.cfg.analysis_public_key:
            self.submitter.refresh_key()
        log.info("sentinel running in %s mode; baseline %s", self.cfg.mode, self.baseline.summary())
        if self.cfg.testing_phase:   # [TESTING-PHASE]
            log.warning("TESTING PHASE: linked over plain http (%s); not for production", self.cfg.server)
        try:
            while True:
                self.tick()
                time.sleep(self.cfg.poll_s)
        except KeyboardInterrupt:
            pass
        finally:
            if self.session:
                self.close_session()
            self.baseline.save(HOME / "baseline.json")
            self.feed.stop()


# ---------------------------------------------------------------- CLI
def cmd_link(a):
    import httpx
    cfg = Config.load()
    cfg.server = a.server.rstrip("/")
    cfg.testing_phase = bool(getattr(a, "testing_phase", False))
    if cfg.server.startswith("http://") and not cfg.testing_phase:   # [TESTING-PHASE]
        raise SystemExit("plain http:// servers are a testing-phase allowance: add --testing-phase, or use https")
    # re-linking is the explicit act of trusting the server's analysis key again (after a rotation)
    cfg.analysis_public_key, cfg.analysis_key_fp = "", ""
    for k in ("client_cert", "client_key", "ca_cert"):
        if getattr(a, k):
            setattr(cfg, k, str(Path(getattr(a, k)).expanduser()))
    verify = cfg.ca_cert or True
    with httpx.Client(base_url=cfg.server, timeout=20, verify=verify,
                      cert=(cfg.client_cert, cfg.client_key) if cfg.client_cert else None) as c:
        c.post("/api/login", json={"password": a.password}).raise_for_status()
        r = c.post("/api/devices/tokens", json={"name": a.name, "kind": "agent"})
        r.raise_for_status()
        cfg.token = r.json()["token"]
    cfg.save()
    ok = Submitter(cfg, HOME).refresh_key()
    print(f"linked as '{a.name}'. analysis key {'ok ' + cfg.analysis_key_fp if ok else 'NOT set on server'}.")
    print(f"mode: {cfg.mode}. run `python -m sentinel mode enforce` when shadow logs look right.")
    print("browser hook: run `python -m sentinel hook` and paste the secret into the extension's options page.")


def cmd_run(a):
    HOME.mkdir(parents=True, exist_ok=True)
    handlers = [logging.FileHandler(HOME / "sentinel.log", encoding="utf-8")]
    if sys.stderr is not None:                      # pythonw has no console
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)
    Agent(Config.load()).run()


def cmd_hook(a):
    """Print the secret the browser extension must send with every event (options page, 'Local agent')."""
    cfg = Config.load()
    print(cfg.hook_secret)


def cmd_status(a):
    cfg = Config.load()
    b = Baseline.load(HOME / "baseline.json", cfg.learn_days)
    print(json.dumps({"server": cfg.server, "mode": cfg.mode, "linked": bool(cfg.token), "analysis_key": cfg.analysis_key_fp or None,
                      "capture_pixels": cfg.capture_pixels, "baseline": b.summary()}, indent=2))
    log_path = HOME / "sessions.log"
    if log_path.exists():
        lines = log_path.read_text().splitlines()[-5:]
        print(f"\nlast {len(lines)} sessions:")
        for l in lines:
            d = json.loads(l)
            print(f"  {time.strftime('%Y-%m-%d %H:%M', time.localtime(d['ts']))}  score {d['score']:3d}  {d['sequence']:14s}  {', '.join(d['tags'][:5])}")


def cmd_mode(a):
    cfg = Config.load()
    cfg.mode = a.mode
    if a.capture is not None:
        cfg.capture_pixels = a.capture
    cfg.save()
    print(f"mode {cfg.mode}, capture_pixels {cfg.capture_pixels}")


def cmd_test_session(a):
    """Synthetic scam through the real rule engine, baseline and submission builder — nothing is sent."""
    cfg = Config.load()
    cfg.mode = "shadow"
    ag = Agent(cfg)
    ag.baseline.started = 0                                    # pretend learning is over
    t = time.time()
    for ev in [
        {"t": t, "kind": "search", "query": "microsoft support phone number"},
        {"t": t + 60, "kind": "nav", "domain": "microsoft-helpdesk-247.top", "url": "https://microsoft-helpdesk-247.top/", "rule": "ext", "verdict": "hold"},
        {"t": t + 300, "kind": "download", "name": "AnyDesk.exe"},
        {"t": t + 330, "kind": "process", "pid": 4242, "name": "anydesk.exe", "path": "C:\\Users\\x\\Downloads\\AnyDesk.exe",
         "parent": "chrome.exe", "signed": False, "signer": None},
        {"t": t + 500, "kind": "nav", "domain": "www.regions.com", "url": "https://www.regions.com/login"},
        {"t": t + 520, "kind": "field_focus", "field": "password"},
        {"t": t + 700, "kind": "clipboard", "kind2": "crypto"},
    ]:
        ag.handle(ev)
    sub = build_submission(cfg, ag.session)
    print(json.dumps({"score": sub.score, "sequence": sub.sequence, "tags": sub.tags, "indicators": sub.indicators,
                      "envelope_bytes": len(sub.envelope or ""), "would_send": cfg.enforce}, indent=2))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="sentinel", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("link"); p.add_argument("--server", required=True); p.add_argument("--password", required=True)
    p.add_argument("--name", default="This PC"); p.add_argument("--client-cert"); p.add_argument("--client-key"); p.add_argument("--ca-cert")
    p.add_argument("--testing-phase", action="store_true", help="[TESTING-PHASE] allow a plain http:// server (LAN / Tailscale)")
    p.set_defaults(fn=cmd_link)
    sub.add_parser("run").set_defaults(fn=cmd_run)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    p = sub.add_parser("mode"); p.add_argument("mode", choices=["shadow", "enforce"])
    p.add_argument("--capture", type=lambda v: v.lower() in ("1", "true", "yes"), default=None); p.set_defaults(fn=cmd_mode)
    sub.add_parser("test-session").set_defaults(fn=cmd_test_session)
    sub.add_parser("hook", help="print the browser-extension hook secret").set_defaults(fn=cmd_hook)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
