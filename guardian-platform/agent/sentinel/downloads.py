"""#13 download guard — the PC half.

    browser extension  ->  {kind: "download", name, origin}  ->  NavFeed  ->  DownloadGuard.note_download()
    tick():  the file lands in the Downloads folder (Chrome's .crdownload / Firefox's .part is gone and the
             size has not changed for two seconds)  ->  a worker thread:
                 filescan.quarantine  (HOME/quarantine/<id>/, marked from the internet, execution denied)
                 filescan.analyze     (Defender, publisher signature, hash reputation, strings)
                 POST /api/f/downloads/scan   {analysis..., machine, origin_url?}  ->  {id, verdict, advice}
                 a results window: verdict colour, the findings in plain words, Keep / Delete
    Keep    ->  filescan.release back to Downloads, POST /{id}/decision {decision: keep}, 24 h watch starts
    Delete  ->  filescan.destroy,                   POST /{id}/decision {decision: delete}
    watch   ->  every 10 s, processes whose exe is the kept file (or whose parent chain leads to one — an
                installer's children) have their established connections resolved to names and posted to
                POST /{id}/observed {hosts}; a reply with flagged_hosts opens the second window,
                "keep or remove?"  ->  POST /{id}/final {decision: keep|uninstall}

Nothing here blocks the agent loop: the analysis (Defender can take a minute), the posts and the windows
each run on their own thread. Linux/macOS, or a Python without tkinter: everything but the window — the
verdict is logged, the file stays quarantined. Dry run (`sentinel test-download <file>`): analysis + window,
nothing posted.
"""
from __future__ import annotations

import gc
import ipaddress
import json
import logging
import os
import queue
import shutil
import socket
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable

log = logging.getLogger("sentinel.downloads")

# ---------------------------------------------------------------- guardian/filescan.py (the server's analysis module)
try:
    from guardian import filescan
except ImportError:                                            # GUARDIAN_SRC unset and not next to agent/
    _root = Path(__file__).resolve().parents[2] / "guardian"
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))
    from guardian import filescan                               # noqa: E402

PARTIAL_SUFFIXES = (".crdownload", ".part", ".download", ".partial", ".tmp", ".opdownload")
STABLE_S = 2.0              # size unchanged for this long = the browser is done writing
PENDING_MAX_S = 60 * 60     # give up waiting for a download after an hour
WATCH_HOURS = 24
WATCH_POLL_S = 10.0
RESOLVE_TIMEOUT_S = 1.0

HEADLINE = {
    "danger": "This download looks dangerous",
    "caution": "Be careful with this download",
    "safe": "This download looks fine",
}
COLOUR = {"danger": "#7a1f1a", "caution": "#8a5a00", "safe": "#2f5d3a"}
WATCH_COLOUR = "#8a5a00"


def downloads_dir() -> Path:
    """The person's Downloads folder (Windows: the shell's known folder; elsewhere ~/Downloads)."""
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                val, _ = winreg.QueryValueEx(k, "{374DE290-123F-4565-9164-39C4925E467B}")
                p = Path(os.path.expandvars(str(val)))
                if p.is_dir():
                    return p
        except OSError:
            pass
    return Path.home() / "Downloads"


# ---------------------------------------------------------------- finish detection
def partial_present(folder: Path, name: str) -> bool:
    """A browser is still writing: Chrome keeps `name.crdownload`, Firefox `name.part`."""
    for suf in PARTIAL_SUFFIXES:
        if (folder / (name + suf)).exists():
            return True
    return False


def final_path(folder: Path, name: str) -> Path | None:
    """Where the finished file is, or None. Browsers rename a clash to `name (1).ext`, so the newest of
    those within the last few minutes counts too."""
    p = folder / name
    if p.is_file():
        return p
    stem, suffix = Path(name).stem, Path(name).suffix
    newest, newest_t = None, 0.0
    try:
        for cand in folder.glob(f"{stem} (*){suffix}"):
            m = cand.stat().st_mtime
            if cand.is_file() and m > newest_t and time.time() - m < 10 * 60:
                newest, newest_t = cand, m
    except OSError:
        return None
    return newest


class Pending:
    """One download the browser announced; waiting for the bytes to settle."""

    def __init__(self, name: str, origin: str, now: float):
        self.name, self.origin, self.since = name, origin, now
        self.size: int | None = None
        self.stable_since = now

    def finished(self, folder: Path, now: float) -> Path | None:
        if partial_present(folder, self.name):
            self.size = None
            return None
        p = final_path(folder, self.name)
        if p is None or partial_present(folder, p.name):
            return None
        try:
            size = p.stat().st_size
        except OSError:
            return None
        if size != self.size:
            self.size, self.stable_since = size, now
            return None
        return p if now - self.stable_since >= STABLE_S else None


# ---------------------------------------------------------------- IP -> name
class HostCache:
    """Recent sites from the browser's nav events, forward-resolved once so a connection's IP can be
    named without a reverse lookup; reverse lookup (1 s cap) as the fallback. Private addresses are
    never reported."""

    def __init__(self, resolve_host: Callable[[str], list[str]] | None = None,
                 reverse: Callable[[str], str | None] | None = None):
        self.recent: deque[str] = deque(maxlen=200)
        self.host_ips: dict[str, list[str]] = {}
        self.ip_name: dict[str, str | None] = {}
        self.resolve_host = resolve_host or _forward
        self.reverse = reverse or _reverse

    def note_nav(self, host: str) -> None:
        host = (host or "").lower().strip(".")
        if host and host not in self.recent:
            self.recent.append(host)

    def name_for(self, ip: str) -> str | None:
        """A hostname (registered domain) for a public IP, or the bare IP when nothing names it;
        None for loopback / private / link-local addresses."""
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return None
        if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_reserved:
            return None
        if ip in self.ip_name:
            return self.ip_name[ip] or ip
        name = None
        for host in reversed(self.recent):
            if host not in self.host_ips:
                self.host_ips[host] = self.resolve_host(host)
                if len(self.host_ips) > 400:
                    self.host_ips.clear()
            if ip in self.host_ips[host]:
                name = host
                break
        if not name:
            name = self.reverse(ip)
        if name:
            name = filescan.registered(name.lower().strip("."))
        self.ip_name[ip] = name
        if len(self.ip_name) > 2000:
            self.ip_name.clear()
        return name or ip


def _with_timeout(fn: Callable, arg, timeout: float = RESOLVE_TIMEOUT_S):
    """Run a blocking resolver on a throwaway thread; None when it does not answer in time."""
    box: list = []

    def run():
        try:
            box.append(fn(arg))
        except (OSError, UnicodeError):
            box.append(None)
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    return box[0] if box else None


def _forward(host: str) -> list[str]:
    r = _with_timeout(lambda h: [a[4][0] for a in socket.getaddrinfo(h, None)], host)
    return sorted(set(r or []))


def _reverse(ip: str) -> str | None:
    r = _with_timeout(lambda a: socket.gethostbyaddr(a)[0], ip)
    return r or None


# ---------------------------------------------------------------- the server
def scan_body(analysis: dict, machine: str, origin_url: str = "") -> dict:
    """The exact body for POST /api/f/downloads/scan: filescan.analyze's dict plus the machine and,
    when the extension said where it came from, the origin (scheme + host only)."""
    body = dict(analysis)
    body["machine"] = (machine or "")[:80]
    if origin_url:
        body["origin_url"] = str(origin_url)[:200]
    return body


def post(submitter, path: str, body: dict, timeout: float = 10.0) -> dict | None:
    """One POST to the server; the reply dict, or None (not linked, rejected, down). Never raises."""
    cfg = submitter.cfg
    if not cfg.server or not cfg.token:
        log.info("download guard: %s not sent, the sentinel is not linked", path)
        return None
    try:
        with submitter.client() as c:
            r = c.post(path, json=body, timeout=timeout)
            if r.status_code >= 400:
                log.warning("download guard: %s rejected (%s)", path, r.status_code)
                return None
            reply = r.json()
    except Exception as exc:                       # httpx errors, bad JSON
        log.warning("download guard: %s failed: %s", path, str(exc)[:120])
        return None
    return reply if isinstance(reply, dict) else None


# ---------------------------------------------------------------- plain words
def plain_findings(analysis: dict, limit: int = 5) -> list[str]:
    """The findings that count against the file, worst first, as short lines a grandparent can read."""
    out = []
    for f in analysis.get("findings") or []:
        if int(f.get("weight", 0)) <= 0:
            continue
        what, detail = str(f.get("what", "")).strip(), str(f.get("detail", "")).strip()
        out.append(f"{what}: {detail}" if detail else what)
        if len(out) >= limit:
            break
    if not out:
        av = next((f for f in analysis.get("findings") or [] if str(f.get("what", "")).startswith("Antivirus")), None)
        out.append(av["detail"] if av else "Nothing stood out in this file.")
    return out


def verdict_text(analysis: dict, reply: dict | None) -> tuple[str, str, list[str], str]:
    """(verdict, headline, lines, advice) for the results window. The server's verdict wins when it answered."""
    verdict = str((reply or {}).get("verdict") or analysis.get("verdict") or "caution")
    if verdict not in HEADLINE:
        verdict = "caution"
    advice = str((reply or {}).get("advice") or analysis.get("advice") or "")
    return verdict, HEADLINE[verdict], plain_findings(analysis), advice


def watch_text(name: str, flagged: list[str]) -> tuple[str, list[str], str]:
    hosts = ", ".join(flagged[:4]) + (" and more" if len(flagged) > 4 else "")
    return ("The program you kept is talking to a server it never mentioned",
            [f"{name} connected to: {hosts}.",
             "A program that quietly talks to new places may be sending your information somewhere."],
            "If you did not expect this program to go online, remove it.")


# ---------------------------------------------------------------- the window
def _tk():
    try:
        import tkinter as tk
        return tk
    except Exception:
        return None


class DecisionWindow:
    """A topmost (not full-screen) tkinter window with a headline, a few lines and two big buttons,
    on its own thread like interrupt.Overlay. show() returns "shown" or "logged"; the chosen button's
    key goes to `on_choice` on a short-lived thread. One window at a time per instance: a second show()
    while one is up is queued and appears when the first closes."""

    def __init__(self, available: bool | None = None):
        self.available = (_tk() is not None) if available is None else available
        self._pending: "queue.Queue[dict]" = queue.Queue()
        self._q: "queue.Queue[str]" = queue.Queue()        # "close" from the agent / tests
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.shown = 0
        self.logged: list[dict] = []

    @property
    def visible(self) -> bool:
        with self._lock:
            return bool(self._thread and self._thread.is_alive())

    def show(self, headline: str, lines: list[str], advice: str, buttons: list[tuple[str, str]],
             on_choice: Callable[[str], None] | None, colour: str = COLOUR["caution"], title: str = "Security Center") -> str:
        state = {"headline": headline, "lines": list(lines), "advice": advice, "buttons": list(buttons),
                 "on_choice": on_choice, "colour": colour, "title": title}
        if not self.available:
            self.logged.append(state)
            log.warning("DOWNLOAD (no window available here): %s | %s | %s", headline, " / ".join(lines), advice)
            return "logged"
        with self._lock:
            self.shown += 1
            if self._thread and self._thread.is_alive():
                self._pending.put(state)
                return "shown"
            self._thread = threading.Thread(target=self._run, args=(state,), name="guardian-download-window", daemon=True)
            self._thread.start()
            return "shown"

    def wait(self, timeout: float | None = None) -> None:
        t = self._thread
        if t:
            t.join(timeout)

    def close(self) -> None:
        """Dismiss the window on screen without a choice (nothing is decided; the file stays where it is)."""
        if self.visible:
            self._q.put("close")

    def _run(self, state: dict) -> None:
        try:
            while state is not None:
                self._window(state)
                if self._drain() == "close":
                    break
                try:
                    state = self._pending.get_nowait()
                except queue.Empty:
                    state = None
        finally:
            gc.collect()        # tear Tcl down on the thread that made it (see interrupt.Overlay)

    def _drain(self) -> str | None:
        last = None
        try:
            while True:
                last = self._q.get_nowait()
        except queue.Empty:
            pass
        return last

    @staticmethod
    def _choose(state: dict, key: str) -> None:
        cb = state.get("on_choice")
        if cb:
            threading.Thread(target=cb, args=(key,), daemon=True).start()

    def _window(self, state: dict) -> None:
        tk = _tk()
        if tk is None:
            log.warning("DOWNLOAD (tkinter failed to start): %s", state["headline"])
            return
        try:
            root = tk.Tk()
        except Exception as exc:
            log.warning("DOWNLOAD (no display: %s): %s", exc, state["headline"])
            return
        bg = state["colour"]
        root.title(state["title"])
        root.configure(bg=bg)
        w, h = 760, 560
        try:
            sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
            root.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")
            root.attributes("-topmost", True)
            root.resizable(False, False)
        except tk.TclError:
            root.geometry(f"{w}x{h}")
        root.protocol("WM_DELETE_WINDOW", lambda: None)      # the buttons are the only way out
        frame = tk.Frame(root, bg=bg)
        frame.pack(expand=True, fill="both", padx=36, pady=28)
        wrap = w - 100
        tk.Label(frame, text=state["headline"], font=("Segoe UI", 26, "bold"), fg="white", bg=bg,
                 wraplength=wrap, justify="left").pack(anchor="w", pady=(0, 14))
        for line in state["lines"][:6]:
            tk.Label(frame, text="• " + line, font=("Segoe UI", 15), fg="white", bg=bg,
                     wraplength=wrap, justify="left").pack(anchor="w", pady=2)
        if state["advice"]:
            tk.Label(frame, text=state["advice"], font=("Segoe UI", 17, "bold"), fg="white", bg=bg,
                     wraplength=wrap, justify="left").pack(anchor="w", pady=(18, 6))
        btns = tk.Frame(frame, bg=bg)
        btns.pack(side="bottom", pady=(10, 0))
        done = {"v": False}

        def finish() -> None:
            done["v"] = True
            try:
                root.destroy()
            except tk.TclError:
                pass

        def choose(key: str) -> None:
            self._choose(state, key)
            finish()

        styles = [("#e0e0e0", "#1a1a1a", "#f0f0f0"), ("#ffd166", "#1a1a1a", "#ffe08a")]
        for i, (label, key) in enumerate(state["buttons"][:2]):
            b, fg, ab = styles[i % 2]
            tk.Button(btns, text=label, font=("Segoe UI", 20, "bold"), bg=b, fg=fg, activebackground=ab,
                      padx=26, pady=14, command=lambda k=key: choose(k)).pack(side="left", padx=16)

        def keep_on_top() -> None:
            if done["v"]:
                return
            try:
                root.lift()
                root.attributes("-topmost", True)
            except tk.TclError:
                return
            root.after(1500, keep_on_top)

        def poll() -> None:
            if done["v"]:
                return
            if self._drain() == "close":
                self._q.put("close")          # _run sees it too and drops the queued windows
                finish()
                return
            root.after(200, poll)

        root.after(200, poll)
        root.after(1500, keep_on_top)
        try:
            root.focus_force()
        except tk.TclError:
            pass
        try:
            root.mainloop()
        finally:
            done["v"] = True


# ---------------------------------------------------------------- the guard
class Scan:
    """One download from quarantine to decision."""

    def __init__(self, local_id: int, src: Path, origin: str):
        self.local_id, self.src, self.origin = local_id, src, origin
        self.qpath: Path | None = None
        self.analysis: dict = {}
        self.reply: dict | None = None
        self.server_id = None
        self.decision: str | None = None


class Watch:
    """The first day after Keep: which processes are the kept program, what they talked to."""

    def __init__(self, server_id, path: Path, name: str, until: float):
        self.server_id, self.path, self.name, self.until = server_id, path, name, until
        self.pids: set[int] = set()
        self.reported: set[str] = set()
        self.flagged: set[str] = set()
        self.last_poll = 0.0
        self.final: str | None = None

    def to_dict(self) -> dict:
        return {"server_id": self.server_id, "path": str(self.path), "name": self.name, "until": self.until,
                "reported": sorted(self.reported), "flagged": sorted(self.flagged)}

    @classmethod
    def from_dict(cls, d: dict) -> "Watch":
        w = cls(d.get("server_id"), Path(d.get("path", "")), str(d.get("name", "")), float(d.get("until", 0)))
        w.reported, w.flagged = set(d.get("reported") or []), set(d.get("flagged") or [])
        return w


def _same_file(a: str, b: Path) -> bool:
    try:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(str(b)))
    except (OSError, ValueError):
        return False


def _parent_chain(pid: int) -> list[int]:
    try:
        import psutil
        return [p.pid for p in psutil.Process(int(pid)).parents()]
    except Exception:
        return []


def _pid_alive(pid: int) -> bool:
    try:
        import psutil
        return psutil.pid_exists(int(pid))
    except Exception:
        return False


class DownloadGuard:
    def __init__(self, submitter, machine: str, home: Path, folder: Path | None = None, dry_run: bool = False,
                 window: DecisionWindow | None = None, analyze: Callable[..., dict] | None = None,
                 outbound: Callable[[int], list[str]] | None = None, hosts: HostCache | None = None,
                 parent_chain: Callable[[int], list[int]] = _parent_chain, pid_alive: Callable[[int], bool] = _pid_alive,
                 threaded: bool = True):
        self.submitter, self.machine, self.home, self.dry_run = submitter, machine, Path(home), dry_run
        self.folder = Path(folder) if folder else downloads_dir()
        self.qdir = self.home / "quarantine"
        self.window = window or DecisionWindow()
        self.analyze = analyze or self._analyze
        self.hosts = hosts or HostCache()
        self.parent_chain, self.pid_alive, self.threaded = parent_chain, pid_alive, threaded
        if outbound is None:
            from . import collector
            outbound = collector.outbound_sessions
        self.outbound = outbound
        self.pending: list[Pending] = []
        self.scans: dict[int, Scan] = {}
        self.watches: list[Watch] = []
        self.posted: list[tuple[str, dict]] = []        # dry run: what would have been sent
        self._lock = threading.Lock()
        self._load_watches()

    # ---- events from the agent
    def note_download(self, ev: dict) -> None:
        name = str(ev.get("name") or "").strip()
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            return
        now = float(ev.get("t", time.time()))
        for p in self.pending:
            if p.name == name:
                p.since, p.origin = now, ev.get("origin") or p.origin
                return
        self.pending.append(Pending(name, str(ev.get("origin") or ""), now))

    def note_nav(self, host: str) -> None:
        self.hosts.note_nav(host)

    def note_process(self, ev: dict) -> None:
        """A new process: is it the kept program, or a child of one (an installer's payload)?"""
        if not self.watches:
            return
        pid = ev.get("pid")
        if not pid:
            return
        path = str(ev.get("path") or "")
        chain = None
        for w in self.watches:
            if w.final:
                continue
            if path and _same_file(path, w.path):
                w.pids.add(int(pid))
                continue
            if chain is None:
                chain = set(self.parent_chain(int(pid)))
            if w.pids & chain:
                w.pids.add(int(pid))

    # ---- the loop
    def tick(self, now: float | None = None) -> None:
        now = now or time.time()
        for p in list(self.pending):
            if now - p.since > PENDING_MAX_S:
                self.pending.remove(p)
                continue
            path = p.finished(self.folder, now)
            if path is not None:
                self.pending.remove(p)
                self.start(path, p.origin)
        for w in list(self.watches):
            if w.final or now > w.until:
                self.watches.remove(w)
                self._save_watches()
                continue
            if now - w.last_poll >= WATCH_POLL_S and w.pids:
                w.last_poll = now
                self._run(self._observe, w)

    def start(self, path: Path, origin: str = "") -> Scan:
        """Quarantine + analyse + report + window, on a worker thread."""
        local_id = int(time.time() * 1000)
        while local_id in self.scans:
            local_id += 1
        scan = Scan(local_id, Path(path), origin)
        self.scans[local_id] = scan
        self._run(self._scan, scan)
        return scan

    def _run(self, fn: Callable, *args) -> None:
        if self.threaded:
            threading.Thread(target=fn, args=args, daemon=True, name="guardian-download").start()
        else:
            fn(*args)

    # ---- scan (worker thread)
    @staticmethod
    def _analyze(path: Path, name: str, origin_url: str) -> dict:
        return filescan.analyze(path, name, origin_url)

    def _scan(self, scan: Scan) -> None:
        try:
            scan.qpath = filescan.quarantine(scan.src, self.qdir, scan.local_id, scan.origin)
        except (OSError, shutil.Error) as exc:
            log.warning("download guard: could not quarantine %s: %s", scan.src.name, exc)
            return
        try:
            scan.analysis = self.analyze(scan.qpath, scan.src.name, scan.origin)
        except Exception as exc:                                 # noqa: BLE001 - analysis must not kill the thread
            log.warning("download guard: analysis of %s failed: %s", scan.src.name, exc)
            scan.analysis = {"name": scan.src.name, "verdict": "caution", "score": 40, "findings": [
                {"what": "Could not be checked", "detail": "The file could not be analysed on this computer.", "weight": 40}],
                "advice": "Only keep it if you know exactly where it came from and expected it."}
        body = scan_body(scan.analysis, self.machine, scan.origin)
        if self.dry_run:
            self.posted.append(("/api/f/downloads/scan", body))
        else:
            scan.reply = post(self.submitter, "/api/f/downloads/scan", body)
            scan.server_id = (scan.reply or {}).get("id")
        verdict, headline, lines, advice = verdict_text(scan.analysis, scan.reply)
        log.warning("download %s: %s (score %s) -> %s", scan.src.name, verdict, scan.analysis.get("score"), scan.server_id or "not sent")
        how = self.window.show(headline, [f"File: {scan.src.name}"] + lines, advice,
                               [("Keep it", "keep"), ("Delete it", "delete")],
                               lambda k, s=scan: self.decide(s.local_id, k), colour=COLOUR[verdict])
        if how == "logged":
            log.warning("download %s stays in quarantine at %s until someone decides", scan.src.name, scan.qpath)

    # ---- the buttons
    def decide(self, local_id: int, choice: str) -> dict | None:
        scan = self.scans.get(local_id)
        if not scan or not scan.qpath or scan.decision:
            return None
        scan.decision = choice = "keep" if choice == "keep" else "delete"
        body = {"decision": choice}
        kept: Path | None = None
        try:
            if choice == "keep":
                kept = filescan.release(scan.qpath, scan.src.parent)
                log.info("download %s kept -> %s", scan.src.name, kept)
            else:
                filescan.destroy(scan.qpath)
                log.info("download %s deleted", scan.src.name)
        except OSError as exc:
            log.warning("download guard: %s of %s failed: %s", choice, scan.src.name, exc)
        reply = None
        if self.dry_run:
            self.posted.append((f"/api/f/downloads/{scan.server_id or 'dry'}/decision", body))
        elif scan.server_id is not None:
            reply = post(self.submitter, f"/api/f/downloads/{scan.server_id}/decision", body)
        if kept is not None and not self.dry_run:
            self.watch(scan.server_id, kept, scan.src.name)
        return reply

    # ---- the first-day watch
    def watch(self, server_id, path: Path, name: str, hours: float = WATCH_HOURS) -> Watch:
        w = Watch(server_id, Path(path), name, time.time() + hours * 3600)
        with self._lock:
            self.watches.append(w)
        self._save_watches()
        return w

    def _observe(self, w: Watch) -> None:
        hosts: set[str] = set()
        for pid in list(w.pids):
            if not self.pid_alive(pid):
                w.pids.discard(pid)
                continue
            for ip in self.outbound(pid):
                name = self.hosts.name_for(ip)
                if name:
                    hosts.add(name)
        new = sorted(hosts - w.reported)
        if not new:
            return
        w.reported |= set(new)
        self._save_watches()
        if w.server_id is None:
            log.info("watch %s: talks to %s (not linked, nothing sent)", w.name, ", ".join(new))
            return
        reply = post(self.submitter, f"/api/f/downloads/{w.server_id}/observed", {"hosts": new})
        flagged = [str(h) for h in ((reply or {}).get("flagged_hosts") or []) if h]
        fresh = [h for h in flagged if h not in w.flagged]
        if not fresh:
            return
        w.flagged |= set(fresh)
        self._save_watches()
        log.warning("watch %s: server flagged %s", w.name, ", ".join(fresh))
        headline, lines, advice = watch_text(w.name, flagged)
        self.window.show(headline, lines, advice, [("Keep it", "keep"), ("Remove it", "uninstall")],
                         lambda k, ww=w: self.final(ww, k), colour=WATCH_COLOUR)

    def final(self, w: Watch, choice: str) -> dict | None:
        choice = "keep" if choice == "keep" else "uninstall"
        if choice == "uninstall":
            from . import interrupt
            for pid in list(w.pids):
                interrupt.terminate_tree(pid)
            try:
                w.path.unlink(missing_ok=True)
            except OSError:
                pass
            w.final = choice
            log.warning("watch %s: removed by the person", w.name)
        else:
            w.flagged |= set(w.reported)          # the person said these are fine; do not ask again
            log.info("watch %s: kept by the person", w.name)
        self._save_watches()
        if w.server_id is None:
            return None
        return post(self.submitter, f"/api/f/downloads/{w.server_id}/final", {"decision": choice})

    # ---- persistence (a restart inside the 24 h keeps watching)
    def _save_watches(self) -> None:
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            (self.home / "download_watch.json").write_text(
                json.dumps([w.to_dict() for w in self.watches if not w.final]), encoding="utf-8")
        except OSError:
            pass

    def _load_watches(self) -> None:
        try:
            data = json.loads((self.home / "download_watch.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return
        now = time.time()
        for d in data if isinstance(data, list) else []:
            try:
                w = Watch.from_dict(d)
            except (TypeError, ValueError):
                continue
            if w.until > now and w.path.exists():
                self.watches.append(w)


# ---------------------------------------------------------------- `sentinel test-download <file>`
def dry_run(path: Path, machine: str = "this-pc", home: Path | None = None, window: DecisionWindow | None = None) -> DownloadGuard:
    """Copy the file into a scratch 'Downloads' folder and run the whole flow on the copy with nothing
    posted. The person's original is never touched. Returns the guard so the caller can print what
    would have been sent."""
    src = Path(path)
    if not src.is_file():
        raise SystemExit(f"not a file: {src}")
    scratch = Path(tempfile.mkdtemp(prefix="guardian-download-"))
    copy = scratch / src.name
    shutil.copy2(src, copy)
    from .config import Config
    from .session import Submitter
    home = home or scratch / "home"
    guard = DownloadGuard(Submitter(Config(), home), machine, home=home, folder=scratch, dry_run=True,
                          window=window, threaded=False)
    guard.start(copy)
    return guard
