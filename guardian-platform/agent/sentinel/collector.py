"""Tier-0 telemetry: what is always collected, with content stripped.

Sources
    processes   psutil polling: new PIDs -> name, path, parent, command line (redacted), signer
    signer      Windows: Get-AuthenticodeSignature (Sysmon-grade: signer, valid?, issue date)
                macOS:   codesign -dv;  Linux: none (marked unknown, never "unsigned")
    windows     foreground/all window titles (Windows via pygetwindow; else the process list only)
    network     per-process established connections (remote tool with an outbound session = live remote control)
    nav feed    the browser extension POSTs {kind, url, title, query} to 127.0.0.1:<port>/event
    clipboard   only a *classification* of the clipboard (crypto address / long number), never the text;
                #15: a hash + the first/last 4 characters, so a swapped payment address can be caught
                (same class, different value within 2 s) and shown without ever keeping the value

Everything here produces event dicts in the attackshape vocabulary. No pixels, no page content,
no keystrokes.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

import psutil

from guardian.guardian_addons.redact import redact

OS = platform.system()
_BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "chrome", "msedge", "firefox", "brave", "safari"}
_CRYPTO = re.compile(r"^(?:bc1[a-z0-9]{25,62}|[13][a-km-zA-HJ-NP-Z1-9]{25,34}|0x[a-fA-F0-9]{40})$")
_LONGNUM = re.compile(r"^\d[\d \-]{8,}\d$")


# ---------------------------------------------------------------- signer
_sig_cache: dict[tuple[str, float], dict] = {}


def signer_info(path: str) -> dict:
    """{"signed": True|False|None, "signer": str|None, "valid": bool|None, "issued": str|None}
    None means "could not tell" (Linux, missing file) — never conflated with unsigned."""
    if not path:
        return {"signed": None, "signer": None, "valid": None, "issued": None}
    try:
        key = (path, __import__("os").path.getmtime(path))
    except OSError:
        return {"signed": None, "signer": None, "valid": None, "issued": None}
    if key in _sig_cache:
        return _sig_cache[key]
    info: dict = {"signed": None, "signer": None, "valid": None, "issued": None}
    try:
        if OS == "Windows":
            ps = ("$s = Get-AuthenticodeSignature -LiteralPath '%s'; "
                  "$c = $s.SignerCertificate; "
                  "[pscustomobject]@{status=$s.Status.ToString(); subject=$(if($c){$c.Subject}else{$null}); "
                  "notbefore=$(if($c){$c.NotBefore.ToString('o')}else{$null})} | ConvertTo-Json -Compress") % path.replace("'", "''")
            exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
            out = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-Command", ps],
                                 capture_output=True, text=True, timeout=8,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
            d = json.loads(out) if out else {}
            status = d.get("status", "")
            if not status:
                # PowerShell could not tell (policy, AppLocker, error): unknown, never "signed"
                info = {"signed": None, "valid": None, "signer": _cn(d.get("subject")), "issued": d.get("notbefore")}
            else:
                # NotSigned, HashMismatch, NotTrusted, UnknownError... anything but Valid counts as unsigned
                # for the rules: a broken or self-signed remote tool is exactly what the rules are for.
                info = {"signed": status == "Valid", "valid": status == "Valid",
                        "signer": _cn(d.get("subject")), "issued": d.get("notbefore")}
        elif OS == "Darwin":
            r = subprocess.run(["codesign", "-dv", "--verbose=2", path], capture_output=True, text=True, timeout=8)
            txt = r.stderr
            m = re.search(r"Authority=([^\n]+)", txt)
            info = {"signed": r.returncode == 0, "valid": r.returncode == 0, "signer": m.group(1).strip() if m else None,
                    "issued": None}
    except (subprocess.SubprocessError, ValueError, OSError):
        pass
    _sig_cache[key] = info
    if len(_sig_cache) > 5000:
        _sig_cache.clear()
    return info


def _cn(subject: str | None) -> str | None:
    if not subject:
        return None
    m = re.search(r"CN=([^,]+)", subject)
    return (m.group(1) if m else subject).strip()[:80]


# ---------------------------------------------------------------- processes
class ProcessWatcher:
    def __init__(self):
        self.known: dict[int, float] = {}
        for p in psutil.process_iter(["pid", "create_time"]):
            self.known[p.info["pid"]] = p.info.get("create_time") or 0

    def poll(self) -> list[dict]:
        """Returns a 'process' event for every process that started since the last poll. Only new
        PIDs are inspected further (exe path, parent, signer); command lines are never recorded."""
        events = []
        live = set()
        for p in psutil.process_iter(["pid", "create_time"]):
            i = p.info
            pid, ct = i["pid"], i.get("create_time") or 0
            live.add(pid)
            if self.known.get(pid) == ct:
                continue
            self.known[pid] = ct
            try:
                proc = psutil.Process(pid)
                with proc.oneshot():
                    name, exe, ppid = proc.name(), proc.exe(), proc.ppid()
            except psutil.Error:
                continue
            try:
                parent = psutil.Process(ppid).name() if ppid else ""
            except psutil.Error:
                parent = ""
            sig = signer_info(exe or "")
            events.append({"t": time.time(), "kind": "process", "pid": pid, "name": (name or "").lower(),
                           "path": exe or "", "parent": parent.lower(),
                           "signed": sig["signed"], "signer": sig["signer"], "valid": sig["valid"],
                           "cert_issued": sig["issued"]})
        for pid in list(self.known):
            if pid not in live:
                del self.known[pid]
        return events


def outbound_sessions(pid: int) -> list[str]:
    """Remote IPs a process is talking to (established only). Used to confirm a remote tool is live."""
    out = []
    try:
        for c in psutil.Process(pid).net_connections(kind="inet"):
            if c.status == psutil.CONN_ESTABLISHED and c.raddr:
                out.append(c.raddr.ip)
    except psutil.Error:
        pass
    return out


# ---------------------------------------------------------------- windows
_pid_names: dict[int, str] = {}


def _pid_name(pid: int | None) -> str:
    """Process name for a pid, cached: the title poll runs every few seconds over every window."""
    if not pid:
        return ""
    if pid not in _pid_names:
        try:
            _pid_names[pid] = psutil.Process(pid).name().lower()
        except psutil.Error:
            _pid_names[pid] = ""
        if len(_pid_names) > 2000:
            _pid_names.clear()
    return _pid_names.get(pid, "")


def window_titles() -> list[dict]:
    """[{title, process, pid}] for visible windows. Titles are redacted before leaving this function;
    `process` is the owning exe name ("chrome.exe", "anydesk.exe"), so a browser tab *about* a remote
    tool can be told from the tool's own window."""
    out = []
    if OS == "Windows":
        try:
            import pygetwindow as gw
            for w in gw.getAllWindows():
                if w.title and w.visible:
                    pid = _hwnd_pid(getattr(w, "_hWnd", 0))
                    out.append({"title": redact(w.title).text[:160], "process": _pid_name(pid), "pid": pid})
        except Exception:
            pass
    return out


def _hwnd_pid(hwnd) -> int | None:
    try:
        import ctypes
        pid = ctypes.c_ulong()
        ctypes.windll.user32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
        return int(pid.value) or None
    except Exception:
        return None


def window_rect(title_substring: str, pid: int | None = None) -> tuple[int, int, int, int] | None:
    """Rectangle of the remote tool's own window. When a pid is given only a window owned by that
    process qualifies, so a browser tab titled "AnyDesk download" is never captured."""
    if OS != "Windows":
        return None
    try:
        import pygetwindow as gw
        for w in gw.getAllWindows():
            if not (w.visible and w.width > 50) or title_substring.lower() not in (w.title or "").lower():
                continue
            if pid is not None and _hwnd_pid(getattr(w, "_hWnd", 0)) != pid:
                continue
            return (w.left, w.top, w.width, w.height)
    except Exception:
        return None
    return None


# ---------------------------------------------------------------- clipboard
def _clipboard_text() -> str:
    try:
        import pyperclip
        return (pyperclip.paste() or "").strip()
    except Exception:
        return ""


def classify_clipboard(text: str) -> str | None:
    t = (text or "").strip()
    if not t or len(t) > 120:
        return None
    if _CRYPTO.match(t):
        return "crypto"
    if _LONGNUM.match(t):
        return "number"
    return None


def clipboard_class() -> str | None:
    """'crypto' | 'number' | None. The clipboard text itself is never stored or sent."""
    return classify_clipboard(_clipboard_text())


def fingerprint(text: str) -> dict | None:
    """{class, hash, head, tail} for a crypto address / account number on the clipboard, None for
    anything else. `hash` is sha256 of the value, `head`/`tail` its first and last 4 characters: enough
    for the person to recognise it, never enough to reconstruct it."""
    t = (text or "").strip()
    c = classify_clipboard(t)
    if not c:
        return None
    return {"class": c, "hash": hashlib.sha256(t.encode("utf-8", "replace")).hexdigest(), "head": t[:4], "tail": t[-4:]}


def clipboard_fingerprint() -> dict | None:
    return fingerprint(_clipboard_text())


class SwapDetector:
    """#15: clipboard-swapper malware replaces a copied payment address with its own a moment after the
    copy. There is no paste hook, so the rule is: the clipboard changed twice within `window_s` to a
    *different* value of the *same* class (crypto -> other crypto, account number -> other number).
    observe() takes a fingerprint (or None) and returns a 'clipboard_swap' event when that happens."""

    def __init__(self, window_s: float = 2.0):
        self.window_s = window_s
        self.last: dict | None = None
        self.last_t = 0.0

    def observe(self, fp: dict | None, now: float | None = None) -> dict | None:
        now = now or time.time()
        if not fp:
            return None
        prev, prev_t = self.last, self.last_t
        if prev and prev["hash"] == fp["hash"]:
            return None                                   # same value still there: not a change
        self.last, self.last_t = fp, now
        if prev and prev["class"] == fp["class"] and now - prev_t <= self.window_s:
            return {"t": now, "kind": "clipboard_swap", "class": fp["class"],
                    "was": f"{prev['head']}…{prev['tail']}", "now": f"{fp['head']}…{fp['tail']}"}
        return None


def swap_message(ev: dict) -> str:
    """The overlay's words for a clipboard swap. Only the first/last 4 characters of each value appear."""
    what, plural = ("payment address", "payment addresses") if ev.get("class") == "crypto" else ("account number", "account numbers")
    return (f"What you pasted is not what you copied. You copied the {what} {ev.get('was', '?')} but the clipboard "
            f"now holds {ev.get('now', '?')}. A program on this computer may be swapping {plural}. "
            "Do not send any money until someone you trust has looked at this computer.")


# ---------------------------------------------------------------- extension feed
class NavFeed:
    """Tiny localhost listener. The browser extension posts navigation, search, download and
    field-focus events here; nothing else is accepted and it never listens off-loopback.

    Every browser tab is also "localhost", so loopback proves nothing: the extension must send the
    per-install secret (config.hook_secret) as X-Guardian-Hook and a JSON content type. No CORS
    headers are ever sent, so a web page cannot even learn whether the sentinel is installed."""

    def __init__(self, port: int, on_event: Callable[[dict], None], secret: str = ""):
        self.port, self.on_event, self.secret = port, on_event, secret
        self.server: ThreadingHTTPServer | None = None

    def start(self) -> None:
        feed = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):   # silence
                pass

            def do_POST(self):
                if self.path != "/event" or self.client_address[0] not in ("127.0.0.1", "::1"):
                    self.send_response(404); self.end_headers(); return
                given = self.headers.get("x-guardian-hook", "")
                ctype = (self.headers.get("content-type") or "").split(";")[0].strip().lower()
                if not feed.secret or not hmac.compare_digest(given, feed.secret) or ctype != "application/json":
                    self.send_response(403); self.end_headers(); return
                try:
                    n = int(self.headers.get("content-length", "0") or 0)
                    if n < 0 or n > 32768:                       # an extension list (#14) is the biggest body
                        self.send_response(413); self.end_headers(); return
                    body = json.loads(self.rfile.read(n) or b"{}")
                    ev = feed.normalize(body) if isinstance(body, dict) else None
                    if ev:
                        feed.on_event(ev)
                    self.send_response(204)
                except (ValueError, TypeError):
                    self.send_response(400)
                self.end_headers()

            def do_OPTIONS(self):
                self.send_response(404); self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @staticmethod
    def normalize(body: dict) -> dict | None:
        kind = body.get("kind")
        t = time.time()
        if kind == "nav":
            url = str(body.get("url", "")).split("?")[0].split("#")[0][:512]     # origin + path only, never the query
            host = url.split("://")[-1].split("/")[0].split(":")[0].lower()
            verdict = body.get("verdict")
            ev = {"t": t, "kind": "nav", "domain": host, "url": redact(url).text,
                  "title": redact(str(body.get("title", ""))).text[:160]}
            if verdict in ("allow", "warn", "block", "hold"):
                ev["verdict"] = verdict
            return ev
        if kind == "search":
            return {"t": t, "kind": "search", "query": redact(str(body.get("query", ""))).text[:200]}
        if kind == "download":
            ev = {"t": t, "kind": "download", "name": str(body.get("name", ""))[:120]}
            origin = str(body.get("url", "") or "").split("?")[0].split("#")[0]          # scheme + host only
            m = re.match(r"^(https?)://([a-z0-9.-]+)", origin, re.I)
            if m:
                ev["origin"] = f"{m.group(1).lower()}://{m.group(2).lower()}"
            return ev
        if kind == "extensions":
            # #14: the browser's installed extensions, scored by the sentinel; names of benign ones never leave the PC
            items = []
            for it in (body.get("items") or [])[:60]:
                if not isinstance(it, dict):
                    continue
                items.append({"id": str(it.get("id", ""))[:64], "name": str(it.get("name", ""))[:80],
                              "perms": [str(p)[:80] for p in (it.get("perms") or [])[:60]],
                              "installType": str(it.get("installType", ""))[:20], "enabled": bool(it.get("enabled", True))})
            return {"t": t, "kind": "extensions", "items": items, "event": "installed" if body.get("event") == "installed" else "audit"}
        if kind == "field_focus":
            f = str(body.get("field", ""))
            return {"t": t, "kind": "field_focus", "field": f if f in ("password", "account", "card", "ssn", "otp", "routing") else "other"}
        if kind == "alert_page":
            return {"t": t, "kind": "window", "title": redact(str(body.get("title", ""))).text[:160], "process": "browser"}
        if kind == "screen_share":
            # the extension saw a tab titled "<site> is sharing your screen" / "Stop sharing"
            return {"t": t, "kind": "screen_share", "title": redact(str(body.get("title", ""))).text[:160], "process": "browser"}
        return None

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
