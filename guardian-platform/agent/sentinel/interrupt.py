"""Area 4: the remote-access interrupt (PC side).

When the rules see a remote-control tool, a screen share, or a money site during remote control, the
sentinel tells the server (`POST /api/f/computers/event`) and, when the reply says so, puts a full-screen
message in front of the person with two big buttons:

    "End session and call <contact>"   kills the remote tool's process tree, posts kind "ended",
                                       then shows the contact's number very large
    "I started this myself"            posts kind "user_started" and closes

The overlay is tkinter (own thread, topmost, re-raised every second so the remote tool cannot cover it).
Where tkinter is missing (a server-less Linux box, a trimmed Python) everything still works: the event is
reported and the message is logged instead of shown. Nothing here ever blocks the agent loop for more
than a few seconds and nothing is spooled: an interrupt that cannot be delivered now is useless later.
"""
from __future__ import annotations

import gc
import json
import logging
import queue
import re
import threading
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger("sentinel.interrupt")

# Browser / meeting-app window titles while a tab or the desktop is being shared.
SCREEN_SHARE = re.compile(r"(?i)(is sharing your screen|stop sharing|screen share)")
# Window titles that say a voice call is up. Conservative on purpose: a wrong "call_active" costs the
# person 25 points on the server, so only titles that *say* a call is in progress count.
CALL_WINDOW = re.compile(r"(?i)(\bin call\b|\bon a call\b|call in progress|incoming call|ongoing call|"
                         r"\bphone link\b|zoom meeting|teams meeting|\bskype\b|whatsapp call|facetime|google voice)")

EVENT_KINDS = ("remote_tool", "screen_share", "danger", "ended", "cleared", "user_started", "extension_risky")

# Plain-words fallbacks when the server did not answer (or answered without a message).
FALLBACK_MESSAGE = {
    "remote_tool": "A remote-control program is running on this computer. If someone on the phone told you "
                   "to install it, that is a scam.",
    "screen_share": "This computer's screen is being shared. If someone on the phone asked you to do this, "
                    "that is a scam.",
    "danger": "Someone may be controlling this computer while a bank or payment site is open. Stop now.",
    "extension_risky": "A browser add-on with very broad powers was installed on this computer. If you did not "
                       "add it on purpose, remove it from the browser's extensions page.",
}
# Overlays that are a warning, not a remote session: one button, no process to end, nothing posted.
ACKNOWLEDGE_KINDS = {"clipboard_swap": "I understand. I will check before I pay."}


# ---------------------------------------------------------------- reporting
def event_body(machine: str, kind: str, tool: str | None = None, signed: bool | None = None,
               context: dict | None = None) -> dict:
    """The exact body sent to POST /api/f/computers/event. Optional fields are left out, not sent as null,
    and the context only carries keys with a value (a missing call_active means "could not tell")."""
    if kind not in EVENT_KINDS:
        raise ValueError(f"unknown computer event kind {kind!r}")
    body: dict = {"machine": (machine or "")[:80], "kind": kind}
    if tool:
        body["tool"] = str(tool)[:60]
    if signed is not None:
        body["signed"] = bool(signed)
    ctx = {k: v for k, v in (context or {}).items() if v is not None}
    if ctx:
        body["context"] = ctx
    return body


def report_event(submitter, machine: str, kind: str, tool: str | None = None, signed: bool | None = None,
                 context: dict | None = None, timeout: float = 3.0) -> dict | None:
    """Post one computer event; returns the reply `{score, interrupt, message, contact}` or None.

    Short timeout, no spool: the agent loop is the thing showing the overlay, so it must never hang on
    the network. A failed post is logged and the caller falls back to its own plain-words message."""
    body = event_body(machine, kind, tool, signed, context)
    cfg = submitter.cfg
    if not cfg.server or not cfg.token:
        log.info("computer event %s not sent: sentinel is not linked", kind)
        return None
    try:
        with submitter.client() as c:
            r = c.post("/api/f/computers/event", json=body, timeout=timeout)
            if r.status_code >= 400:
                log.warning("computer event %s rejected (%s)", kind, r.status_code)
                return None
            reply = r.json()
    except Exception as exc:                       # httpx errors, bad JSON: never raise into the loop
        log.warning("computer event %s failed: %s", kind, str(exc)[:120])
        return None
    if not isinstance(reply, dict):
        return None
    log.info("computer event %s (%s) -> score %s interrupt %s", kind, tool or "-", reply.get("score"), reply.get("interrupt"))
    return reply


def remember(path: Path, body: dict, reply: dict | None) -> None:
    """Keep the last event + reply for `sentinel status`. Best effort."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"ts": time.time(), "event": body, "reply": reply}, indent=2), encoding="utf-8")
    except OSError:
        pass


def last_event(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def should_interrupt(reply: dict | None, kind: str, enforce: bool) -> bool:
    """The server decides; enforce mode adds its own floor for the worst case so a dead server never
    means a silent bank session under remote control."""
    if reply and bool(reply.get("interrupt")):
        return True
    return bool(enforce and kind == "danger")


def message_for(reply: dict | None, kind: str) -> str:
    msg = (reply or {}).get("message")
    if isinstance(msg, str) and msg.strip():
        return msg.strip()
    return FALLBACK_MESSAGE.get(kind, FALLBACK_MESSAGE["remote_tool"])


def contact_for(reply: dict | None) -> dict:
    c = (reply or {}).get("contact")
    if not isinstance(c, dict):
        return {}
    return {"name": str(c.get("name") or "")[:60], "phone": str(c.get("phone") or "")[:40]}


def call_active_hint(titles: list[str]) -> bool | None:
    """True when a window says a call is up; None (omit) otherwise — the sentinel cannot tell a quiet
    phone call from no call, and must not claim it can."""
    for t in titles:
        if CALL_WINDOW.search(t or ""):
            return True
    return None


def suspicious_site_minutes(events: list[dict], now: float) -> int | None:
    """Minutes since the newest nav the server flagged (warn/block/hold); None when there was none."""
    latest = None
    for e in events:
        if e.get("kind") == "nav" and e.get("verdict") in ("warn", "block", "hold"):
            t = float(e.get("t", 0))
            latest = t if latest is None else max(latest, t)
    if latest is None:
        return None
    return max(0, int((now - latest) // 60))


# ---------------------------------------------------------------- ending the session
def terminate_tree(pid: int, grace: float = 2.0) -> int:
    """Terminate a process and everything it spawned. Returns how many processes were ended."""
    try:
        import psutil
    except ImportError:
        return 0
    try:
        root = psutil.Process(int(pid))
        procs = root.children(recursive=True) + [root]
    except (psutil.Error, ValueError):
        return 0
    for p in procs:
        try:
            p.terminate()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(procs, timeout=grace)
    for p in alive:
        try:
            p.kill()
        except psutil.Error:
            pass
    return len(procs) - sum(1 for p in alive if p.is_running())


# ---------------------------------------------------------------- overlay
def _tk():
    try:
        import tkinter as tk
        return tk
    except Exception:          # ImportError, or a tcl that cannot start
        return None


class Overlay:
    """One full-screen, topmost tkinter window on its own thread.

    show() returns "shown" (a new window), "updated" (the one already on screen got the new words — never
    two at once) or "logged" (no tkinter here). Everything tkinter happens on the overlay thread; the agent
    talks to it through a queue."""

    def __init__(self, available: bool | None = None):
        self.available = (_tk() is not None) if available is None else available
        self._q: "queue.Queue[tuple]" = queue.Queue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._state: dict = {}          # message, contact, pids, post, kind
        self.shown = 0                  # counters make the decision logic testable without tkinter
        self.updated = 0

    @property
    def visible(self) -> bool:
        with self._lock:
            return bool(self._thread and self._thread.is_alive())

    def show(self, message: str, contact: dict | None = None, pids: list[int] | None = None,
             post: Callable[[str], None] | None = None, kind: str = "remote_tool") -> str:
        state = {"message": message, "contact": contact or {}, "pids": [int(p) for p in (pids or [])],
                 "post": post, "kind": kind}
        with self._lock:
            self._state = state
            if not self.available:
                log.warning("INTERRUPT (no overlay available here): %s", message)
                return "logged"
            if self._thread and self._thread.is_alive():
                self.updated += 1
                self._q.put(("update", state))
                return "updated"
            self.shown += 1
            self._thread = threading.Thread(target=self._run, args=(state,), name="guardian-overlay", daemon=True)
            self._thread.start()
            return "shown"

    def close(self) -> None:
        if self.visible:
            self._q.put(("close", None))

    def wait(self, timeout: float | None = None) -> None:
        t = self._thread
        if t:
            t.join(timeout)

    # ---- actions (run on the overlay thread, so the agent loop never waits on them)
    def _end_session(self, state: dict) -> None:
        ended = 0
        for pid in state.get("pids") or []:
            ended += terminate_tree(pid)
        log.warning("remote session ended by the person: %d process(es) stopped", ended)
        self._post(state, "ended")

    def _user_started(self, state: dict) -> None:
        if (state.get("kind") or "") in ACKNOWLEDGE_KINDS:
            log.info("the person acknowledged the %s warning", state.get("kind"))
            return
        log.info("the person says they started the remote session themselves")
        self._post(state, "user_started")

    @staticmethod
    def _post(state: dict, kind: str) -> None:
        post = state.get("post")
        if not post:
            return
        # the network call must not freeze the window; the thread is short-lived and daemonic
        threading.Thread(target=post, args=(kind,), daemon=True).start()

    # ---- the window itself
    def _run(self, state: dict) -> None:
        try:
            self._window(state)
        finally:
            # the Tcl interpreter must be torn down on the thread that made it, or Tcl complains
            # ("Tcl_AsyncDelete: async handler deleted by the wrong thread") whenever the collector runs
            # elsewhere; the widgets live in reference cycles, so collect here before the thread ends
            gc.collect()

    def _window(self, state: dict) -> None:
        tk = _tk()
        if tk is None:
            log.warning("INTERRUPT (tkinter failed to start): %s", state["message"])
            return
        try:
            root = tk.Tk()
        except Exception as exc:
            log.warning("INTERRUPT (no display: %s): %s", exc, state["message"])
            return
        root.title("Security Center")
        root.configure(bg="#7a1f1a")
        try:
            root.attributes("-fullscreen", True)
            root.attributes("-topmost", True)
        except tk.TclError:
            root.geometry("1200x800")
        root.protocol("WM_DELETE_WINDOW", lambda: None)      # the buttons are the only way out
        frame = tk.Frame(root, bg="#7a1f1a")
        frame.pack(expand=True, fill="both", padx=60, pady=40)
        width = max(600, root.winfo_screenwidth() - 160)

        title = tk.Label(frame, text="Stop. Please read this.", font=("Segoe UI", 44, "bold"), fg="white", bg="#7a1f1a")
        title.pack(pady=(10, 20))
        body = tk.Label(frame, text=state["message"], font=("Segoe UI", 30), fg="white", bg="#7a1f1a",
                        wraplength=width, justify="center")
        body.pack(pady=(0, 30))
        btns = tk.Frame(frame, bg="#7a1f1a")
        btns.pack(pady=10)
        end_btn = tk.Button(btns, font=("Segoe UI", 26, "bold"), bg="#ffd166", fg="#1a1a1a", activebackground="#ffe08a",
                            padx=30, pady=18, wraplength=width // 2 - 60)
        end_btn.pack(side="left", padx=20)
        mine_btn = tk.Button(btns, text="I started this myself", font=("Segoe UI", 26), bg="#e0e0e0", fg="#1a1a1a",
                             activebackground="#f0f0f0", padx=30, pady=18)
        mine_btn.pack(side="left", padx=20)
        phone = tk.Label(frame, text="", font=("Segoe UI", 96, "bold"), fg="white", bg="#7a1f1a")
        note = tk.Label(frame, text="", font=("Segoe UI", 30), fg="white", bg="#7a1f1a", wraplength=width, justify="center")

        current = {"state": state, "done": False}

        def end_label(st: dict) -> str:
            name = (st.get("contact") or {}).get("name")
            return f"End session and call {name}" if name else "End session and call for help"

        def apply(st: dict) -> None:
            current["state"] = st
            body.config(text=st["message"])
            end_btn.config(text=end_label(st))
            ack = ACKNOWLEDGE_KINDS.get(st.get("kind") or "")
            if ack:
                end_btn.pack_forget()
                mine_btn.config(text=ack)
            else:
                end_btn.pack(side="left", padx=20, before=mine_btn)
                mine_btn.config(text="I started this myself")
            root.lift()

        def on_end() -> None:
            st = current["state"]
            end_btn.config(state="disabled")
            mine_btn.pack_forget()
            threading.Thread(target=self._end_session, args=(st,), daemon=True).start()
            c = st.get("contact") or {}
            title.config(text="The remote session has been ended.")
            body.config(text=f"Now call {c.get('name') or 'your trusted contact'}." if c.get("name") else
                        "Now call someone you trust and tell them what happened.")
            btns.pack_forget()
            if c.get("phone"):
                phone.config(text=c["phone"])
                phone.pack(pady=(20, 10))
            note.config(text="Call them now. Do not call any number the person on the phone gave you.")
            note.pack(pady=(0, 30))
            close_btn = tk.Button(frame, text="I have called them", font=("Segoe UI", 24), bg="#e0e0e0", fg="#1a1a1a",
                                  padx=30, pady=14, command=finish)
            close_btn.pack(pady=10)

        def on_mine() -> None:
            self._user_started(current["state"])
            finish()

        def finish() -> None:
            current["done"] = True
            try:
                root.destroy()
            except tk.TclError:
                pass

        def poll() -> None:
            if current["done"]:
                return
            try:
                while True:
                    op, payload = self._q.get_nowait()
                    if op == "update":
                        apply(payload)
                    elif op == "close":
                        finish()
                        return
            except queue.Empty:
                pass
            root.after(200, poll)

        def keep_on_top() -> None:
            if current["done"]:
                return
            try:
                root.lift()
                root.attributes("-topmost", True)
            except tk.TclError:
                return
            root.after(1000, keep_on_top)

        end_btn.config(command=on_end)
        mine_btn.config(command=on_mine)
        apply(state)
        root.after(200, poll)
        root.after(1000, keep_on_top)
        try:
            root.focus_force()
        except tk.TclError:
            pass
        try:
            root.mainloop()
        finally:
            current["done"] = True
