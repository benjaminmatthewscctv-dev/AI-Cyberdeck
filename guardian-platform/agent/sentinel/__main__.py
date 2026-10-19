"""Guardian desktop sentinel.

    python -m sentinel link --server https://your-box --password <admin>   mint an agent token, fetch the analysis key
    python -m sentinel run                                                  start watching (shadow by default)
    python -m sentinel status                                               baseline + last sessions
    python -m sentinel mode enforce|shadow
    python -m sentinel test-session                                         feed a synthetic scam and show what would be sent
    python -m sentinel test-overlay                                         show the remote-access interrupt screen (no server)
    python -m sentinel test-download <file>                                 analyse a copy of a file + show the Keep/Delete window (no server)

Runs as the logged-in user (no admin needed). Windows: put a shortcut to `pythonw -m sentinel run`
in shell:startup, or register a scheduled task at logon. Everything lives in ~/.guardian-agent/.
"""
from __future__ import annotations

import argparse
import json
import logging
import queue
import socket
import sys
import time
from collections import deque
from pathlib import Path

from . import capture, collector, downloads, extensions, interrupt
from .baseline import Baseline
from .config import HOME, Config
from .rules import REMOTE_TOOLS, RuleState
from .session import Session, Submitter, build_submission

log = logging.getLogger("sentinel")

LAST_COMPUTER_EVENT = HOME / "last_computer_event.json"
_REPORT_AGAIN_S = 10 * 60          # the same remote tool / share is reported once per ten minutes
_TITLE_POLL_S = 5.0
_HOOK_EVERY_S = 6 * 3600           # tell the server our loopback hook (for "Link this browser") at start and every 6 h
_HOOK_RETRY_S = 30 * 60            # sooner after a failure (the server may still be starting)


class Agent:
    def __init__(self, cfg: Config, dry_run: bool = False):
        self.cfg = cfg
        self.dry_run = dry_run                      # test-session: build computer events, send none
        self.dry_events: list[dict] = []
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
        # area 4: the remote-access interrupt
        self.machine = socket.gethostname()
        self.overlay = interrupt.Overlay()
        self._reported: dict[tuple, float] = {}        # (kind, tool/title) -> when it was last reported
        self._titles: list[dict] = []                   # last window-title poll, for the call_active hint
        self._seen_titles: set[str] = set()
        self._last_titles = 0.0
        # #13 download guard, #14 extension audit, #15 clipboard swap
        self.downloads = downloads.DownloadGuard(self.submitter, self.machine, home=HOME, dry_run=dry_run)
        self.extensions = extensions.ExtensionAudit(HOME / "extensions_reported.json", self.report)
        self.swaps = collector.SwapDetector()
        self._hook_next = time.time() + _HOOK_EVERY_S   # run() registers at start; tick() repeats it from then on
        self._hook_failing = False

    # ---------------------------------------------------------------- core
    def handle(self, ev: dict) -> None:
        kind = ev.get("kind")
        if kind == "extensions":                       # #14: scored and reported, never part of a session
            self.extensions.handle(ev)
            return
        if kind == "download":
            self.downloads.note_download(ev)
        elif kind == "nav":
            self.downloads.note_nav(ev.get("domain", ""))
        elif kind == "process":
            self.downloads.note_process(ev)
        events, trigger = self.rules.evaluate(ev)
        for a in self.baseline.observe(events[0] if events else ev):
            e2, t2 = self.rules.evaluate(a)
            events += e2
            trigger = trigger or t2
        now = float(ev.get("t", time.time()))
        was_danger = bool(self.session and self.session.danger)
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
        self.area4(ev, events, trigger, now, was_danger)
        if kind == "clipboard_swap":                   # #15: the warning itself; the values stay on this PC
            how = self.overlay.show(collector.swap_message(ev), {}, [], post=None, kind="clipboard_swap")
            log.warning("clipboard swap (%s) %s", ev.get("class"), how)

    # ---------------------------------------------------------------- area 4: remote-access interrupt
    def area4(self, ev: dict, events: list[dict], trigger: str | None, now: float, was_danger: bool) -> None:
        """Tell the server about a remote tool / screen share / money site under remote control and put
        the interrupt screen up when it (or enforce mode, for danger) says so."""
        kind = ev.get("kind")
        if kind == "screen_share" or (kind == "window" and interrupt.SCREEN_SHARE.search(ev.get("title", "") or "")):
            self.report("screen_share", tool=ev.get("process") or None, key=ev.get("title", ""), now=now)
        if trigger == "danger" and not was_danger:
            tool = self._live_tool()
            self.report("danger", tool=tool.get("tool"), signed=tool.get("signed"), money_site=True, now=now)
        elif trigger == "open":
            tool = self._remote_tool_event(events)
            if tool:
                self.report("remote_tool", tool=tool["tool"], signed=tool.get("signed"), pid=tool.get("pid"), now=now)

    @staticmethod
    def _tool_name(text: str) -> str | None:
        m = REMOTE_TOOLS.search(text or "")
        return m.group(1).lower().replace(" ", "") if m else None

    def _remote_tool_event(self, events: list[dict]) -> dict | None:
        """The remote-tool process or window that caused this trigger, as {tool, signed, pid}."""
        for e in events:
            rule = e.get("rule") or ""
            if e.get("kind") == "process" and rule.startswith("H1"):
                return {"tool": self._tool_name(f"{e.get('name', '')} {e.get('path', '')}") or e.get("name", ""),
                        "signed": e.get("signed"), "pid": e.get("pid")}
            if e.get("kind") == "window" and rule == "H1w":
                return {"tool": self._tool_name(e.get("title", "")), "signed": None, "pid": e.get("pid")}
        return None

    def _live_tool(self) -> dict:
        """The remote tool currently running (for a danger event), or {} when none is known."""
        for e in self.rules.remote_pids.values():
            return {"tool": self._tool_name(f"{e.get('name', '')} {e.get('path', '')}") or e.get("name"), "signed": e.get("signed")}
        return {}

    def _context(self, now: float, money_site: bool) -> dict:
        events = list(self.recent) + (self.session.events if self.session else [])
        return {"call_active": interrupt.call_active_hint([w.get("title", "") for w in self._titles]),
                "suspicious_site_min": interrupt.suspicious_site_minutes(events, now),
                "money_site": money_site}

    def report(self, kind: str, tool: str | None = None, signed: bool | None = None, pid: int | None = None,
               money_site: bool = False, key: str | None = None, now: float | None = None) -> dict | None:
        """One computer event -> server -> maybe the overlay. Never raises, never blocks for long."""
        now = now or time.time()
        dedupe = (kind, key or tool or "")
        if now - self._reported.get(dedupe, 0) < _REPORT_AGAIN_S:
            return None
        self._reported[dedupe] = now
        context = self._context(now, money_site)
        body = interrupt.event_body(self.machine, kind, tool, signed, context)
        if self.dry_run:
            self.dry_events.append(body)
            return None
        reply = interrupt.report_event(self.submitter, self.machine, kind, tool, signed, context)
        interrupt.remember(LAST_COMPUTER_EVENT, body, reply)
        if self.session:
            self.session.add({"t": now, "kind": "computer_event", "event": kind, "tool": tool or "",
                              "score": (reply or {}).get("score"), "interrupt": bool((reply or {}).get("interrupt"))})
        if interrupt.should_interrupt(reply, kind, self.cfg.enforce):
            pids = sorted({p for p in self.rules.remote_pids} | ({int(pid)} if pid else set()))
            how = self.overlay.show(interrupt.message_for(reply, kind), interrupt.contact_for(reply), pids,
                                    post=lambda k, t=tool: self.followup(k, t), kind=kind)
            log.warning("interrupt %s for %s (%s)", how, kind, tool or "-")
        return reply

    def followup(self, kind: str, tool: str | None) -> None:
        """'ended' / 'user_started' from the overlay buttons (runs on a short-lived thread)."""
        reply = interrupt.report_event(self.submitter, self.machine, kind, tool)
        interrupt.remember(LAST_COMPUTER_EVENT, interrupt.event_body(self.machine, kind, tool), reply)

    def poll_titles(self, now: float) -> None:
        """Every few seconds: new window titles that name a remote tool or a screen share go through the
        rules. Everything else on screen is ignored — this is not a window logger."""
        if now - self._last_titles < _TITLE_POLL_S:
            return
        self._last_titles = now
        self._titles = collector.window_titles()
        current: set[str] = set()
        for w in self._titles:
            title = w.get("title", "")
            current.add(title)
            if title in self._seen_titles:
                continue
            if interrupt.SCREEN_SHARE.search(title):
                self.handle({"t": now, "kind": "screen_share", "title": title, "process": w.get("process", ""), "pid": w.get("pid")})
            elif REMOTE_TOOLS.search(title):
                self.handle({"t": now, "kind": "window", "title": title, "process": w.get("process", ""), "pid": w.get("pid")})
        self._seen_titles = current

    def register_hook(self, now: float | None = None) -> bool:
        """POST /api/agent/hook {machine, port, secret} so the admin panel's "Link this browser" can hand the
        extension this PC's loopback port and secret (nothing to paste). Only when linked; never raises; a failure
        is logged once, quietly, with the status only (never the secret) and retried in 30 minutes."""
        now = now or time.time()
        cfg = self.cfg
        if self.dry_run or not cfg.server or not cfg.token or not cfg.hook_secret:
            self._hook_next = now + _HOOK_EVERY_S
            return False
        body = {"machine": self.machine, "port": int(cfg.listen_port), "secret": cfg.hook_secret}
        why = ""
        try:
            with self.submitter.client() as c:
                r = c.post("/api/agent/hook", json=body, timeout=5.0)
            if r.status_code < 300:
                self._hook_next = now + _HOOK_EVERY_S
                if self._hook_failing:
                    log.info("browser hook registered with the server again")
                self._hook_failing = False
                return True
            why = f"status {r.status_code}"
        except Exception as exc:                       # httpx errors and anything else: never into the loop
            why = type(exc).__name__
        self._hook_next = now + _HOOK_RETRY_S
        if not self._hook_failing:
            log.info("browser hook not registered with the server (%s); will try again later", why)
        self._hook_failing = True
        return False

    def tick(self) -> None:
        now = time.time()
        if now >= self._hook_next:
            self.register_hook(now)
        for ev in self.procs.poll():
            self.handle(ev)
        self.poll_titles(now)
        for pid in list(self.rules.remote_pids):
            if pid not in self.procs.known:
                self.rules.note_exit(pid)
                if self.session:
                    self.session.add({"t": now, "kind": "remote_session", "state": "end", "tool": self.rules.remote_pids.get(pid, {}).get("name", "")})
        while not self.inbox.empty():
            self.handle(self.inbox.get_nowait())
        self.downloads.tick(now)
        fp = collector.clipboard_fingerprint()         # a class + hash, never the text
        swap = self.swaps.observe(fp, now)
        if swap:
            self.handle(swap)
        if self.session:
            c = fp["class"] if fp else None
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
        self.register_hook()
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
    last = interrupt.last_event(LAST_COMPUTER_EVENT)
    if last:
        ev, reply = last.get("event") or {}, last.get("reply")
        print(f"\nlast computer event: {time.strftime('%Y-%m-%d %H:%M', time.localtime(last.get('ts', 0)))}  "
              f"{ev.get('kind', '?')}  tool {ev.get('tool') or '-'}  signed {ev.get('signed', '?')}")
        if reply:
            print(f"  server: score {reply.get('score')}  interrupt {reply.get('interrupt')}  contact {(reply.get('contact') or {}).get('name') or '-'}")
            if reply.get("message"):
                print(f"  message: {reply['message']}")
        else:
            print("  server: no reply (not linked or unreachable)")
    else:
        print("\nlast computer event: none")


def cmd_test_overlay(a):
    """Show the interrupt screen with sample words. Nothing is sent and nothing is terminated — the
    'End session' button only switches to the call-now view."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ov = interrupt.Overlay()
    if not ov.available:
        raise SystemExit("tkinter is not available in this Python; the overlay would only be logged here")
    posted = []
    how = ov.show("A remote-control program (AnyDesk) started on this computer while you were on the phone. "
                  "If someone told you to install it, that is a scam.",
                  {"name": a.contact, "phone": a.phone}, pids=[], post=posted.append, kind="remote_tool")
    print(f"overlay {how}; press one of the two buttons to close it")
    ov.wait()
    print(f"closed. the sentinel would have posted: {posted or ['nothing']}")


def cmd_test_download(a):
    """Analyse a COPY of a file exactly as a real download would be (quarantine, filescan, the results
    window) and print what would have been posted. The original file is not touched; nothing is sent."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    win = downloads.DecisionWindow()
    guard = downloads.dry_run(Path(a.path), machine=socket.gethostname(), window=win)
    scan = next(iter(guard.scans.values()))
    an = scan.analysis
    print(json.dumps({"file": scan.src.name, "verdict": an.get("verdict"), "score": an.get("score"), "kind": an.get("kind"),
                      "sha256": an.get("sha256"), "findings": downloads.plain_findings(an, limit=10),
                      "expected_hosts": (an.get("expected_hosts") or [])[:20], "quarantined_at": str(scan.qpath),
                      "would_post": [{"path": p, "body_keys": sorted(b)} for p, b in guard.posted]}, indent=2))
    if not win.available:
        print("tkinter is not available in this Python; the window was logged instead. The copy stays in quarantine.")
        return
    print("the results window is open: press Keep or Delete")
    win.wait()
    time.sleep(1.0)                                            # the button's work runs on a short thread
    print(f"decision: {scan.decision or 'none'}; would have posted: "
          + json.dumps([{"path": p, "body": (b if 'decision' in b else '<analysis>')} for p, b in guard.posted]))
    print(f"scratch copy folder: {guard.folder} (safe to delete)")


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
    ag = Agent(cfg, dry_run=True)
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
                      "envelope_bytes": len(sub.envelope or ""), "would_send": cfg.enforce,
                      "computer_events": ag.dry_events}, indent=2))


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
    p = sub.add_parser("test-overlay", help="show the remote-access interrupt screen with sample words (no server)")
    p.add_argument("--contact", default="Sam"); p.add_argument("--phone", default="256-555-0142"); p.set_defaults(fn=cmd_test_overlay)
    sub.add_parser("hook", help="print the browser-extension hook secret").set_defaults(fn=cmd_hook)
    p = sub.add_parser("test-download", help="analyse a copy of a file and show the Keep/Delete window (no server)")
    p.add_argument("path"); p.set_defaults(fn=cmd_test_download)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
