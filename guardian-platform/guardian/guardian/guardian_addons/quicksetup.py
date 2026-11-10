"""Quick setup from anywhere (Part 5): live setup checklist, one-tap browser link, write-only settings, test alert, restart.

Every route needs the admin session (require_auth) except POST /api/agent/hook, which needs the desktop sentinel's own
device token (TokenStore kind "agent"). Mounted from guardian_addons.integrate.install, right after the admin panel.

Routes
    POST /api/agent/hook                 agent token   {machine, port, secret}   -> {ok}
    POST /api/admin/quick/link-browser   admin         {name?, machine?}         -> {server, token, agent: {port, secret, machine} | null}
    GET  /api/admin/quick/status         admin         -> [{id, title, ok: true|false|null, detail, action?}]
    GET  /api/admin/quick/settings       admin         -> [{key, label, help, set, hint, group, kind, choices?, pending}]
    POST /api/admin/quick/settings       admin         {key, value}              -> {ok, key, set, restart_needed: true}
    POST /api/admin/quick/test-alert     admin         -> {sent, error?}
    POST /api/admin/quick/restart        admin         {confirm: "restart"}      -> {restarting: true, back_in_s: 15}

`action` on a status item is {kind, label, href?, key?} with kind one of
    "link_browser" | "test_alert" | "settings" | "restart" | "open" (href = a page on this server).

Security rules
  * Settings are write-only. Neither route ever returns a value: `set` is a yes/no and `hint` is the host name for URL
    keys, the home tunnel address (TUNNEL_ENDPOINT, itself a host name), the Email Trail alias domain and the watch mailbox's
    domain only ("" for everything else). Only ALLOWED keys can be written; their values are validated first.
  * server.env is rewritten atomically (a temp file in the same folder, then os.replace) with comments, blank lines,
    order, line endings and a UTF-8 byte-order mark kept as they were, after a timestamped copy server.env.bak-<ts>
    (the newest five are kept). launch.py loads the file with os.environ.setdefault, so the FIRST active line for a
    key is the one that counts: that line is replaced and any later duplicates are removed. "" removes the key.
  * The link-browser reply is the only place an extension token or the sentinel's hook secret leaves the server. It is
    sent with Cache-Control: no-store and never logged.

Where server.env is (in this order)
    1. app.state.quicksetup.env_path_override   tests point this at a temp file
    2. $GUARDIAN_ENV_FILE                        deploy/windows/launch.py sets it to the file it loaded
    3. <DATA_DIR>/../server.env                  the Windows layout (E:\\Guardian\\sentinel\\data -> ...\\server.env);
                                                 covers a server started by an older launch.py
    Not found -> settings are read from the running process and saving answers 503 with a plain reason.

Restart (Windows only, otherwise 501)
    The server spawns a detached, windowless cmd.exe that waits about three seconds and runs the guardian-server
    scheduled task, then the server exits about one second after the reply has gone out. The task's
    ensure-running.ps1 finds port 8080 free and starts a fresh server. The wait uses `ping -n 4 127.0.0.1`
    rather than `timeout /t 3`: timeout refuses to run without a console ("Input redirection is not supported")
    and would fire the task at once, before the old server has let go of the port. When `schtasks /Run` is refused
    (a server started by hand, not by the task), ensure-running.ps1 is run directly instead. One restart per 60 s.
    Tests replace `spawn` and `exit` on app.state.quicksetup.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from .tokens import Device, TokenStore

log = logging.getLogger("guardian.quicksetup")

ROOT = Path(__file__).resolve().parents[3]                 # guardian-platform/
ENSURE_RUNNING = ROOT / "deploy" / "windows" / "ensure-running.ps1"
TASK_NAME = "guardian-server"
BACK_IN_S = 15
RESTART_EVERY_S = 60
TEST_ALERT_EVERY_S = 5
BACKUPS_KEPT = 5
TEST_MESSAGE = "Test from Guardian: alerts reach this phone."
BOM = b"\xef\xbb\xbf"

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_hooks (
    machine TEXT PRIMARY KEY,
    device_id INTEGER NOT NULL,
    port INTEGER NOT NULL,
    secret TEXT NOT NULL,
    updated REAL NOT NULL
);
"""

# key -> (group, label, help, kind). kind: url | urls | secret | text | partner | choice | host (a host name or public IP)
SETTINGS: dict[str, tuple[str, str, str, str]] = {
    "NTFY_URL": ("Alerts", "Alert address (ntfy)",
                 "The ntfy topic address your phone subscribes to, for example https://ntfy.sh/your-topic.", "url"),
    "NTFY_TOKEN": ("Alerts", "Alert access token",
                   "Only needed when the ntfy topic is protected with an access token.", "secret"),
    "DASHBOARD_URL": ("Alerts", "Link in alerts",
                      "The address an alert opens when tapped, for example this panel's Tailscale address.", "url"),
    "UNIFI_URL": ("Home network", "UniFi controller address",
                  "The address of your UniFi console, for example https://192.168.1.1.", "url"),
    "UNIFI_API_KEY": ("Home network", "UniFi API key", "Made in the UniFi console under Control Plane, then API.", "secret"),
    "UNIFI_SITE": ("Home network", "UniFi site name", "Usually \"default\".", "text"),
    "TUNNEL_ENDPOINT": ("Home network", "Home address for phones away from home",
                        "Your home's internet name from the router's dynamic DNS (UniFi: Settings, Internet, WAN, "
                        "Dynamic DNS), for example home.example.ui.com, or your home's public internet address. "
                        "Phones use it to reach home through the tunnel.", "host"),
    "DUCKDNS_DOMAIN": ("Home network", "Free home name (DuckDNS)",
                       "The name you picked at duckdns.org, for example smith-home (Guardian adds .duckdns.org). Guardian keeps it pointed at your home, so phones can find home through the tunnel, and gets a free https certificate for it (Let's Encrypt) so family phones reach the app without Tailscale. Needs the DuckDNS token too.",
                       "duckdns"),
    "DUCKDNS_TOKEN": ("Home network", "DuckDNS token", "Shown at the top of duckdns.org after you sign in.", "secret"),
    "GMAIL_CLIENT_ID": ("Mail", "Gmail client ID", "From the Google Cloud console, OAuth client for a web application.", "secret"),
    "GMAIL_CLIENT_SECRET": ("Mail", "Gmail client secret", "Shown next to the Gmail client ID.", "secret"),
    "MS_CLIENT_ID": ("Mail", "Outlook client ID", "From the Microsoft Entra admin center, App registrations.", "secret"),
    "MS_CLIENT_SECRET": ("Mail", "Outlook client secret", "Made under Certificates and secrets in the same app registration.", "secret"),
    "MAIL_REDIRECT_URI": ("Mail", "Mail sign-in return address",
                          "Only if the default does not work: the address the mail provider sends you back to.", "url"),
    "HIBP_API_KEY": ("Threat lookups", "Have I Been Pwned key", "Turns on breach alerts for the family's email addresses.", "secret"),
    "MALWAREBAZAAR_KEY": ("Threat lookups", "abuse.ch key",
                          "Free key from auth.abuse.ch. Turns on the URLhaus and ThreatFox scam-site lists and lets "
                          "Guardian look up downloaded files (MalwareBazaar).", "secret"),
    "FTC_API_KEY": ("Threat lookups", "FTC data key", "Reads the FTC's do-not-call complaints at the full rate (api.data.gov).", "secret"),
    "BANK_PARTNER_KEYS": ("Bank and cards", "Bank partner keys",
                          "One or more id:secret pairs, separated by commas, given to your bank's alert service.", "partner"),
    "CARD_PARTNER_KEYS": ("Bank and cards", "Card partner keys",
                          "One or more id:secret pairs, separated by commas, given to your card processor.", "partner"),
    "CARD_ADAPTER": ("Bank and cards", "Card connection", "\"sandbox\" for testing, \"processor\" for a real card processor.", "choice"),
    # Part 10: which phone apps this household runs, and devices left out of the filter on purpose
    "GUARDIAN_APPS": ("Apps and devices", "Apps for this household",
                      "\"both\" (the security app and Guardian Money), \"security\" or \"money\". Each app works on its own; "
                      "the one you leave out is not offered to phones.", "choice"),
    "OPEN_CLIENT_IPS": ("Apps and devices", "Devices left open",
                        "IP addresses of devices Guardian should not filter at all, separated by commas, for example "
                        "192.168.1.50. Nothing is blocked, paused or recorded for them. Give each one a fixed address "
                        "on the router first, or the opening moves to whichever device gets that address next.", "ips"),
    "MCP_ALLOWED_ORIGINS": ("Assistants", "Assistant web pages allowed",
                            "Web addresses (origins) of assistant pages that may talk to Guardian, separated by commas.", "urls"),
    # Part 8 Identity Shield: the owner's own optional keys (shield_tools.py); each one only adds a check
    "METADEFENDER_KEY": ("Identity Shield", "MetaDefender key",
                         "Checks downloaded files against many virus scanners by their fingerprint (metadefender.com, free key).", "secret"),
    "CHECKPHISH_KEY": ("Identity Shield", "CheckPhish key",
                       "Adds a fake-website scanner to the link checker (checkphish.bolster.ai, free key).", "secret"),
    "URLSCAN_KEY": ("Identity Shield", "urlscan.io key",
                    "Lets \"Look at it safely\" open a suspicious link on urlscan.io's computers and show a picture. Scans are always unlisted.", "secret"),
    "SIMPLELOGIN_KEY": ("Identity Shield", "SimpleLogin key",
                        "Makes email aliases (stand-in addresses) for sign-ups. From SimpleLogin, Settings, API Keys.", "secret"),
    "ADDY_KEY": ("Identity Shield", "addy.io key",
                 "Makes email aliases with addy.io instead of, or as well as, SimpleLogin. From addy.io, Settings, API.", "secret"),
    "TWILIO_ACCOUNT_SID": ("Identity Shield", "Twilio account SID",
                           "Optional: tells you if a number that called is an internet (VoIP) line, and the caller name. Starts with AC.", "secret"),
    "TWILIO_AUTH_TOKEN": ("Identity Shield", "Twilio auth token", "Shown next to the account SID in the Twilio console.", "secret"),
    # Part 8B Email Trail (trail.py): the alias domain added to Google Workspace and its one watch mailbox user
    "TRAIL_DOMAIN": ("Email Trail", "Alias domain",
                     "The domain (or subdomain) added to Google Workspace for sign-up aliases, for example trail.example.com. "
                     "Every alias Guardian makes ends in it.", "domain"),
    "TRAIL_MAILBOX": ("Email Trail", "Watch mailbox",
                      "The Workspace user that the alias domain's catch-all delivers to, for example trail@example.com. "
                      "Link it in Security Center after saving.", "email"),
    "TRAIL_GMAIL_CLIENT_ID": ("Email Trail", "Watch mailbox client ID",
                              "Optional: the Internal OAuth client from the Workspace's own Cloud project. Without it the "
                              "Gmail client ID above is used.", "secret"),
    "TRAIL_GMAIL_CLIENT_SECRET": ("Email Trail", "Watch mailbox client secret", "Shown next to the watch mailbox client ID.", "secret"),
}
ALLOWED = tuple(SETTINGS)
CHOICES = {"CARD_ADAPTER": ("sandbox", "processor"), "GUARDIAN_APPS": ("both", "security", "money")}

# optional integrations shown on the checklist: id -> (title, keys needed together, alternative key sets)
INTEGRATIONS: list[tuple[str, str, list[tuple[str, ...]]]] = [
    ("unifi", "Home network check (UniFi)", [("UNIFI_URL", "UNIFI_API_KEY")]),
    ("mail", "Mailbox scanning", [("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET"), ("MS_CLIENT_ID", "MS_CLIENT_SECRET")]),
    ("breach", "Breach alerts", [("HIBP_API_KEY",)]),
    ("files", "abuse.ch lists and download checks", [("MALWAREBAZAAR_KEY",)]),
    ("ftc", "Do-not-call complaints (FTC)", [("FTC_API_KEY",)]),
    ("bank", "Bank alerts", [("BANK_PARTNER_KEYS",)]),
    ("cards", "Card alerts", [("CARD_PARTNER_KEYS",)]),
    ("assistants", "Assistant web pages (MCP)", [("MCP_ALLOWED_ORIGINS",)]),
    ("aliases", "Email aliases (SimpleLogin or addy.io)", [("SIMPLELOGIN_KEY",), ("ADDY_KEY",)]),
    ("phone_lookup", "Caller line check (Twilio Lookup)", [("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN")]),
    ("metadefender", "File checks (MetaDefender)", [("METADEFENDER_KEY",)]),
    ("checkphish", "Fake-website scanner (CheckPhish)", [("CHECKPHISH_KEY",)]),
    ("urlscan", "Look at a link safely (urlscan.io)", [("URLSCAN_KEY",)]),
    ("trail", "Email Trail (who has my email)", [("TRAIL_DOMAIN", "TRAIL_MAILBOX")]),
]

_MACHINE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$")
_SECRET = re.compile(r"^[A-Za-z0-9_\-]{16,200}$")         # the sentinel's token_urlsafe secret; the extension accepts only this
_PARTNER_ID = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_SITE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_DOMAIN = re.compile(r"^(?=.{4,200}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_MAILBOX = re.compile(r"^[a-z0-9](?:[a-z0-9._+-]{0,62}[a-z0-9])?@([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
# Part 8 keys with a known shape: (pattern, plain reason). A wrong paste is caught here, not at the first lookup.
KEY_SHAPES: dict[str, tuple[re.Pattern, str]] = {
    "TWILIO_ACCOUNT_SID": (re.compile(r"^AC[0-9a-fA-F]{32}$"), "A Twilio account SID starts with AC and has 32 more letters and numbers."),
    "TWILIO_AUTH_TOKEN": (re.compile(r"^[0-9a-fA-F]{32}$"), "A Twilio auth token is 32 letters and numbers."),
    "METADEFENDER_KEY": (re.compile(r"^[0-9a-fA-F]{32}$"), "A MetaDefender key is 32 letters and numbers."),
    "URLSCAN_KEY": (re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"),
                    "A urlscan.io key looks like 8-4-4-4-12 letters and numbers with dashes."),
    "CHECKPHISH_KEY": (re.compile(r"^[A-Za-z0-9_\-]{16,128}$"), "A CheckPhish key is one long run of letters and numbers."),
    "SIMPLELOGIN_KEY": (re.compile(r"^[A-Za-z0-9_\-]{16,128}$"), "A SimpleLogin key is one long run of letters and numbers."),
    "ADDY_KEY": (re.compile(r"^[A-Za-z0-9_\-|.]{16,400}$"), "An addy.io key is one long run of letters and numbers."),
}


# ---------------------------------------------------------------- models
class HookBody(BaseModel):
    machine: str = Field(min_length=1, max_length=64)
    port: int = Field(ge=1024, le=65535)
    secret: str = Field(min_length=16, max_length=200)


class LinkBody(BaseModel):
    name: Optional[str] = Field(default=None, max_length=60)
    machine: Optional[str] = Field(default=None, max_length=64)


class SettingBody(BaseModel):
    key: str = Field(min_length=1, max_length=64)
    value: str = Field(default="", max_length=4000)


class RestartBody(BaseModel):
    confirm: str = Field(default="", max_length=20)


# ---------------------------------------------------------------- server.env
def _line_key(line: str) -> str | None:
    """The key an env line sets, read exactly the way launch.py's load_env reads it (None for comments and blanks)."""
    s = line.strip()
    if not s or s.startswith("#") or "=" not in s:
        return None
    return s.split("=", 1)[0].strip()


def read_env(path: Path) -> dict[str, str]:
    """KEY -> value as launch.py would load it: the first active line wins, surrounding quotes dropped."""
    raw = path.read_bytes()
    text = (raw[len(BOM):] if raw.startswith(BOM) else raw).decode("utf-8", errors="replace")
    out: dict[str, str] = {}
    for line in text.splitlines():
        k = _line_key(line)
        if k and k not in out:
            out[k] = line.split("=", 1)[1].strip().strip('"')
    return out


def _backup_name(path: Path) -> Path:
    ts = time.strftime("%Y%m%d-%H%M%S")
    cand = path.with_name(f"{path.name}.bak-{ts}")
    n = 2
    while cand.exists():
        cand = path.with_name(f"{path.name}.bak-{ts}-{n}")
        n += 1
    return cand


def prune_backups(path: Path, keep: int = BACKUPS_KEPT) -> None:
    olds = sorted(path.parent.glob(f"{path.name}.bak-*"), key=lambda p: (p.stat().st_mtime_ns, p.name))
    for p in olds[:-keep] if keep else olds:
        try:
            p.unlink()
        except OSError:
            pass


def write_env(path: Path, key: str, value: str) -> None:
    """Set (or with value "" remove) one key in an env file, atomically, keeping everything else byte for byte."""
    raw = path.read_bytes()
    bom = raw.startswith(BOM)
    text = (raw[len(BOM):] if bom else raw).decode("utf-8")
    eol = "\r\n" if "\r\n" in text else "\n"
    trailing = text.endswith(("\n", "\r"))
    lines = text.splitlines()
    out: list[str] = []
    done = False
    for line in lines:
        if _line_key(line) == key:
            if not done and value:
                out.append(f"{key}={value}")
            done = True                       # later duplicates are dropped: only the first ever counted
            continue
        out.append(line)
    if not done and value:
        out.append(f"{key}={value}")
    body = eol.join(out) + (eol if (trailing or not done) and out else "")
    data = (BOM if bom else b"") + body.encode("utf-8")

    shutil.copy2(path, _backup_name(path))
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{secrets.token_hex(4)}")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(5):              # a virus scanner can hold the file for a moment on Windows
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.1)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    prune_backups(path)


def _is_http_url(v: str) -> bool:
    try:
        p = urlsplit(v)
        return p.scheme in ("http", "https") and bool(p.hostname)
    except ValueError:
        return False


def validate(key: str, value: str) -> str:
    """The cleaned value, or ValueError with a plain-English reason. "" means clear."""
    if key not in SETTINGS:
        raise ValueError("That setting can't be changed from here.")
    value = (value or "").strip()
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("Paste the value on one line, without line breaks or hidden characters.")
    if not value:
        return ""
    if value[0] == '"' or value[-1] == '"':
        raise ValueError("Leave out the quotation marks.")
    kind = SETTINGS[key][3]
    if kind == "url":
        if " " in value or not _is_http_url(value):
            raise ValueError("This needs a web address that starts with http:// or https://.")
    elif kind == "urls":
        parts = [p.strip() for p in value.split(",")]
        if not all(parts) or not all(_is_http_url(p) and " " not in p and urlsplit(p).path in ("", "/") for p in parts):
            raise ValueError("List web addresses like https://example.com, separated by commas, with nothing after the name.")
        value = ",".join(p.rstrip("/") for p in parts)
    elif kind == "partner":
        parts = [p.strip() for p in value.split(",")]
        for p in parts:
            kid, sep, sec = p.partition(":")
            if not sep or not _PARTNER_ID.match(kid.strip()) or len(sec.strip()) < 8 or re.search(r"\s", sec.strip()):
                raise ValueError("Write each key as id:secret (a secret of at least 8 characters), separated by commas.")
        value = ",".join(f"{a.strip()}:{b.strip()}" for a, _, b in (p.partition(":") for p in parts))
    elif kind == "choice":
        value = value.lower()
        if value not in CHOICES[key]:
            raise ValueError("Choose " + " or ".join(CHOICES[key]) + ".")
    elif kind == "ips":
        from ..config import parse_open_clients
        nets = parse_open_clients(value)             # ValueError carries the plain reason
        value = ",".join(str(n.network_address) if n.num_addresses == 1 else str(n) for n in nets)
    elif kind == "host":
        from ..guardian_features.tunnel import validate_endpoint
        value = validate_endpoint(value)            # ValueError carries the plain reason
    elif kind == "duckdns":
        from ..guardian_features.tunnel import clean_duckdns_domain
        value = clean_duckdns_domain(value)
    elif kind == "domain":
        value = value.lower().rstrip(".").removeprefix("@")
        if not _DOMAIN.match(value):
            raise ValueError("Type just the domain name, for example trail.example.com (no https:// and no @).")
    elif kind == "email":
        value = value.lower()
        if not _MAILBOX.match(value):
            raise ValueError("Type one email address, for example trail@example.com.")
    elif key == "UNIFI_SITE":
        if not _SITE.match(value):
            raise ValueError("A site name uses only letters, numbers, dashes and underscores.")
    else:
        if re.search(r"\s", value):
            raise ValueError("Keys and IDs have no spaces. Copy it again without the spaces.")
        shape = KEY_SHAPES.get(key)
        if shape and not shape[0].match(value):
            raise ValueError(shape[1])
    return value


def hint_of(key: str, value: str) -> str:
    """Host name only, for URL-like keys; "" for everything else. Never any part of a secret."""
    if not value:
        return ""
    kind = SETTINGS[key][3]
    if kind == "host":                              # a home address is a host name already, never a secret
        return value
    if kind in ("ips", "choice"):                   # a device list or a choice is no secret: show what is set
        return value
    if kind == "duckdns":
        return value + ".duckdns.org"
    if kind == "domain":                            # the alias domain is public by design (it is in every alias)
        return value
    if kind == "email":                             # the watch mailbox: only its domain is shown
        return value.rpartition("@")[2]
    if kind == "url":
        try:
            return urlsplit(value).hostname or ""
        except ValueError:
            return ""
    if kind == "urls":
        hosts = []
        for p in value.split(","):
            try:
                h = urlsplit(p.strip()).hostname
            except ValueError:
                h = None
            if h:
                hosts.append(h)
        return ", ".join(hosts)
    return ""


# ---------------------------------------------------------------- restart helpers
def restart_command(task: str = TASK_NAME, ensure: Path = ENSURE_RUNNING) -> str:
    """The cmd.exe line the detached helper runs (see the module docstring for why ping, not timeout)."""
    line = f"ping -n 4 127.0.0.1 >nul & schtasks /Run /TN {task} >nul 2>&1"
    if ensure.exists():
        line += f' || powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{ensure}"'
    return f'cmd.exe /d /s /c "{line}"'


def spawn_detached(command: str) -> None:
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen(command, creationflags=flags, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True, cwd=os.environ.get("SystemRoot") or None)


def _git_commit() -> str | None:
    for d in [ROOT, *ROOT.parents]:
        g = d / ".git"
        if not g.is_dir():
            continue
        try:
            head = (g / "HEAD").read_text().strip()
            if not head.startswith("ref:"):
                return head[:7] or None
            ref = head[4:].strip()
            if (g / ref).exists():
                return (g / ref).read_text().strip()[:7] or None
            packed = g / "packed-refs"
            if packed.exists():
                for line in packed.read_text().splitlines():
                    if line.endswith(" " + ref):
                        return line[:7]
        except OSError:
            return None
        return None
    return None


def _ago(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 90:
        return "just now" if s < 60 else "a minute ago"
    if s < 3600:
        return f"{s // 60} minutes ago"
    if s < 86400:
        h = s // 3600
        return f"{h} hour{'s' if h != 1 else ''} ago"
    d = s // 86400
    return f"{d} day{'s' if d != 1 else ''} ago"


def _span(seconds: float) -> str:
    s = max(0, int(seconds))
    d, rem = divmod(s, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d} d {h} h"
    if h:
        return f"{h} h {m} min"
    return f"{m} min"


def _clock(ts: float) -> str:
    return time.strftime("%b %d %H:%M", time.localtime(ts))


def _on(value: str | None) -> bool:
    return (value or "").strip().strip('"').lower() in ("1", "true", "yes", "on")


def production_items(qs: "QuickSetup", s: Any, now: float) -> list[dict]:
    """Shadow mode, the testing-phase allowances and the nightly backup, in plain words. Status only: SHADOW and
    TESTING_PHASE are changed in server.env on the PC (they are not Quick setup settings)."""
    from .. import backup
    from .shadow import shadow_enabled
    saved: dict[str, str] = {}
    path = qs.env_path()
    if path is not None:
        try:
            saved = read_env(path)
        except OSError:
            saved = {}

    def later(key: str, running: bool) -> str:
        if key in saved and _on(saved[key]) != running:
            return f" server.env now says {key}={saved[key]}; restart Guardian to apply it."
        return ""

    out = []
    shadow = shadow_enabled()
    out.append({"id": "shadow", "title": "Blocking", "ok": not shadow,
                "detail": ("Shadow mode: Guardian only watches \u2014 it never blocks. What it would have stopped is "
                           "listed in Security Center. To start blocking, set SHADOW=0 in server.env on the PC and restart."
                           if shadow else "On: Guardian blocks the scam sites it finds.") + later("SHADOW", shadow)})
    testing = bool(getattr(s, "testing_phase", False))
    out.append({"id": "testing", "title": "Test allowances", "ok": not testing,
                "detail": ("Test allowances on: Tailscale devices may use the home filter directly, http:// links and "
                           "peers are accepted, and the panel shows a test banner. For everyday use set TESTING_PHASE=0 "
                           "in server.env on the PC and restart."
                           if testing else "Off: production settings.") + later("TESTING_PHASE", testing)})
    try:
        b = backup.backup_status(s.data_dir)
    except Exception:   # noqa: BLE001
        b = {}
    last = b.get("last_ok")
    keep = f"{b.get('daily', 0)} daily and {b.get('weekly', 0)} weekly copies kept in {b.get('dir', 'the backups folder')}."
    if b.get("last_error"):
        ok, detail = False, f"The last backup failed ({b['last_error']}). {keep}"
    elif not last:
        ok, detail = False, (f"No backup yet. Guardian copies its databases when it starts and every night at "
                             f"{b.get('hour', 3)}:00.")
    elif now - float(last) > 36 * 3600:
        ok, detail = False, f"The last good copy is from {_ago(now - float(last))}. {keep}"
    else:
        ok, detail = True, f"Last copy {_ago(now - float(last))}. {keep}"
    out.append({"id": "backups", "title": "Nightly backup", "ok": ok,
                "detail": detail + " To put one back: stop Guardian, then python -m guardian.backup restore <day>."})
    # Part 10: devices left open are easy to forget, so they are always shown; and which apps this household runs
    from .. import brand
    open_nets = list(getattr(s, "open_client_nets", None) or [])
    shown = ", ".join(str(n.network_address) if n.num_addresses == 1 else str(n) for n in open_nets)
    out.append({"id": "open_devices", "title": "Devices left open", "ok": True,
                "detail": (f"Not filtered at all: {shown}. Nothing is blocked, paused or recorded for "
                           f"{'this device' if len(open_nets) == 1 else 'these devices'}. Change the list in Quick setup, "
                           "Apps and devices." if open_nets else "None: every device that uses Guardian is filtered.")
                + (" The saved list is different; restart Guardian to apply it."
                   if "OPEN_CLIENT_IPS" in saved and saved["OPEN_CLIENT_IPS"].strip().strip('"') != shown else "")})
    names = brand.names()
    on = brand.enabled_apps()
    out.append({"id": "apps", "title": "Apps for this household", "ok": True,
                "detail": " and ".join(names[a] for a in on) + ("." if len(on) > 1 else
                          f" only. {names[[a for a in brand.APP_IDS if a not in on][0]]} is not offered to phones.")})
    return out


# ---------------------------------------------------------------- state
class QuickSetup:
    """Everything the routes need that tests swap out: where server.env is, how to restart, how to push."""

    def __init__(self, settings: Any):
        self.settings = settings
        self.env_path_override: Path | None = None
        self.windows = os.name == "nt"
        self.spawn: Callable[[str], None] = spawn_detached
        self.exit: Callable[[], None] = lambda: os._exit(0)
        self.send_push: Callable[[str, str], Any] | None = None      # async (title, message) -> (sent, error)
        self.started = time.time()
        self.commit = _git_commit()
        self.last_restart = 0.0
        self.last_test_try = 0.0
        self.lock = threading.Lock()

    def env_path(self) -> Path | None:
        if self.env_path_override is not None:
            return Path(self.env_path_override)
        named = os.environ.get("GUARDIAN_ENV_FILE", "").strip()
        if named and Path(named).is_file():
            return Path(named)
        data_dir = getattr(self.settings, "data_dir", None)
        if data_dir:
            cand = Path(str(data_dir)).resolve().parent / "server.env"
            if cand.is_file():
                return cand
        return None

    def saved_values(self) -> tuple[dict[str, str], bool]:
        """(allow-listed key -> value as saved, from_file). Values stay inside the server."""
        p = self.env_path()
        if p is not None:
            try:
                env = read_env(p)
                return {k: env.get(k, "") for k in ALLOWED}, True
            except OSError:
                pass
        return {k: os.environ.get(k, "") for k in ALLOWED}, False

    def pending(self, saved: dict[str, str], from_file: bool) -> list[str]:
        """Allow-listed keys whose saved value differs from what the running server loaded."""
        if not from_file:
            return []
        return [k for k in ALLOWED if (saved.get(k) or "") != (os.environ.get(k) or "").strip().strip('"')]


# ---------------------------------------------------------------- mount
def mount_quicksetup(app: FastAPI, ctx: Any, require_auth: Callable) -> QuickSetup:
    s = ctx.settings
    db = ctx.db
    conn = db.conn_shared
    conn.executescript(SCHEMA)
    conn.commit()
    tokens: TokenStore = app.state.addons["tokens"]
    qs = QuickSetup(s)
    app.state.quicksetup = qs

    async def default_push(title: str, message: str) -> tuple[bool, str | None]:
        n = ctx.notifier
        if not getattr(n, "enabled", False):
            return False, "Alerts are not set up yet. Add the alert address under Settings and keys, then restart Guardian."
        params = {"title": title, "priority": "high", "tags": "white_check_mark"}
        if s.dashboard_url:
            params["click"] = s.dashboard_url
        headers = {"Authorization": f"Bearer {s.ntfy_token}"} if getattr(s, "ntfy_token", None) else {}
        try:
            r = await n.client.post(s.ntfy_url, content=message.encode(), params=params, headers=headers, timeout=8)
        except httpx.HTTPError as exc:
            return False, f"The alert service could not be reached ({type(exc).__name__})."
        if r.status_code >= 300:
            return False, f"The alert service said no (HTTP {r.status_code}). Check the alert address and token."
        return True, None

    qs.send_push = default_push

    def default_exit() -> None:
        h = getattr(app.state, "dns_handler", None)
        try:
            if h is not None and hasattr(h, "flush_stats"):
                h.flush_stats()
        except Exception:   # noqa: BLE001 - exiting anyway
            pass
        logging.shutdown()
        os._exit(0)

    qs.exit = default_exit

    # ---- the sentinel registers its loopback hook (agent device token only)
    async def agent_device(authorization: str | None = Header(default=None)) -> Device:
        tok = authorization.split(" ", 1)[1].strip() if authorization and " " in authorization else None
        d = tokens.lookup(tok)
        if not d:
            raise HTTPException(401, "This device is not linked to Security Center")
        if d.kind != "agent":
            raise HTTPException(403, "Only the desktop sentinel can register its hook.")
        return d

    agent = APIRouter(prefix="/api/agent", tags=["agent"])

    @agent.post("/hook")
    def register_hook(body: HookBody, d: Device = Depends(agent_device)):
        machine = body.machine.strip()
        if not _MACHINE.match(machine):
            raise HTTPException(400, "The machine name can use letters, numbers, dots and dashes.")
        if not _SECRET.match(body.secret):
            raise HTTPException(400, "The hook secret does not look right.")
        conn.execute("INSERT INTO agent_hooks(machine, device_id, port, secret, updated) VALUES (?,?,?,?,?) "
                     "ON CONFLICT(machine) DO UPDATE SET device_id=excluded.device_id, port=excluded.port, "
                     "secret=excluded.secret, updated=excluded.updated",
                     (machine.lower(), d.id, body.port, body.secret, time.time()))
        conn.commit()
        return {"ok": True}

    app.include_router(agent)

    def hook_for(machine: str | None) -> dict | None:
        base = ("SELECT h.machine, h.port, h.secret FROM agent_hooks h JOIN api_devices d ON d.id=h.device_id "
                "WHERE d.revoked=0 AND d.kind='agent'")
        row = None
        if machine:
            row = conn.execute(base + " AND h.machine=? ORDER BY h.updated DESC LIMIT 1", (machine.strip().lower(),)).fetchone()
        if row is None:
            row = conn.execute(base + " ORDER BY h.updated DESC LIMIT 1").fetchone()
        return {"port": row[1], "secret": row[2], "machine": row[0]} if row else None

    def request_origin(request: Request) -> str:
        """The origin the admin page was loaded from: the browser's Origin header when it names this server (it carries
        the real scheme behind Tailscale's https proxy), else the request's own base URL."""
        hosts = {h.strip().lower() for h in (request.headers.get("host", ""), request.headers.get("x-forwarded-host", "")) if h.strip()}
        o = request.headers.get("origin", "").strip()
        if o and o != "null":
            try:
                p = urlsplit(o)
                if p.scheme in ("http", "https") and p.netloc.lower() in hosts and p.path in ("", "/"):
                    return f"{p.scheme}://{p.netloc}"
            except ValueError:
                pass
        b = request.base_url
        return f"{b.scheme}://{b.netloc}"

    # ================================================================ admin routes
    q = APIRouter(prefix="/api/admin/quick", tags=["quick-setup"], dependencies=[Depends(require_auth)])

    @q.post("/link-browser")
    def link_browser(request: Request, body: Optional[LinkBody] = None):
        body = body or LinkBody()
        machine = (body.machine or "").strip()
        name = (body.name or "").strip() or f"Chrome on {machine or socket.gethostname()}"
        name = name[:60]
        # earlier links with the same name that never checked in are dead ends: revoke them
        conn.execute("UPDATE api_devices SET revoked=1 WHERE kind='extension' AND revoked=0 AND last_seen IS NULL AND name=?", (name,))
        conn.commit()
        dev, token = tokens.mint(name, "extension")
        log.info("Admin panel linked a browser (device %s)", dev.id)       # never the token
        return JSONResponse({"server": request_origin(request), "token": token, "agent": hook_for(machine or None)},
                            headers={"Cache-Control": "no-store"})

    @q.get("/settings")
    def get_settings():
        saved, from_file = qs.saved_values()
        pend = set(qs.pending(saved, from_file))
        out = []
        for k, (group, label, help_, kind) in SETTINGS.items():
            v = saved.get(k, "")
            item = {"key": k, "label": label, "help": help_, "set": bool(v), "hint": hint_of(k, v), "group": group,
                    "kind": kind, "pending": k in pend}
            if k in CHOICES:
                item["choices"] = list(CHOICES[k])
            out.append(item)
        return out

    @q.post("/settings")
    def post_setting(body: SettingBody):
        key = body.key.strip().upper()
        if key not in SETTINGS:
            raise HTTPException(400, "That setting can't be changed from here.")
        try:
            value = validate(key, body.value)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        path = qs.env_path()
        if path is None:
            raise HTTPException(503, "Guardian could not find its server.env file on this machine, so nothing was saved.")
        with qs.lock:
            try:
                write_env(path, key, value)
            except (OSError, UnicodeDecodeError):
                log.exception("Saving a setting to server.env failed")
                raise HTTPException(500, "Guardian could not save the settings file. Nothing was changed.")
        log.info("Admin panel %s %s in server.env", "set" if value else "cleared", key)   # the key only
        return {"ok": True, "key": key, "set": bool(value), "restart_needed": True}

    @q.post("/test-alert")
    async def test_alert():
        now = time.time()
        if now - qs.last_test_try < TEST_ALERT_EVERY_S:
            raise HTTPException(429, "A test alert was just sent. Wait a few seconds.")
        qs.last_test_try = now
        try:
            sent, error = await qs.send_push("Security Center test", TEST_MESSAGE)
        except Exception as exc:   # noqa: BLE001 - a broken notifier is a result, not an outage
            sent, error = False, f"Sending failed ({type(exc).__name__})."
        db.kv_set("quick:last_test", json.dumps({"ts": now, "sent": bool(sent), "error": None if sent else (error or "")}))
        return {"sent": True} if sent else {"sent": False, "error": error or "The alert was not sent."}

    @q.post("/restart")
    def restart(body: RestartBody):
        if body.confirm != "restart":
            raise HTTPException(400, "Confirm the restart first.")
        if not qs.windows:
            raise HTTPException(501, "Restarting from the panel works only on the Windows PC that runs Guardian. "
                                     "Restart it by hand on this machine.")
        now = time.time()
        with qs.lock:
            if now - qs.last_restart < RESTART_EVERY_S:
                raise HTTPException(429, "Guardian is already restarting. Wait a minute and try again.")
            qs.last_restart = now
        try:
            qs.spawn(restart_command())
        except OSError as exc:
            qs.last_restart = 0.0
            log.warning("Could not start the restart helper: %s", exc)
            raise HTTPException(500, "Guardian could not start the restart. It is still running as before.")
        log.warning("Restart requested from the admin panel; this server exits in about a second")

        def leave_soon() -> None:
            t = threading.Timer(1.0, qs.exit)
            t.daemon = True
            t.start()

        return JSONResponse({"restarting": True, "back_in_s": BACK_IN_S}, background=BackgroundTask(leave_soon))

    @q.get("/status")
    async def status():
        return await checklist()

    app.include_router(q)

    # ================================================================ the checklist
    def _devices(kind: str) -> list[tuple]:
        return conn.execute("SELECT id, name, last_seen FROM api_devices WHERE revoked=0 AND kind=?", (kind,)).fetchall()

    def _last_test() -> dict | None:
        try:
            return json.loads(db.kv_get("quick:last_test") or "null")
        except ValueError:
            return None

    async def checklist() -> list[dict]:
        now = time.time()
        saved, from_file = qs.saved_values()
        pend = qs.pending(saved, from_file)
        items: list[dict] = []

        # ---- server
        bits = [f"Running since {_clock(qs.started)} (up {_span(now - qs.started)}), process {os.getpid()}."]
        if qs.commit:
            bits.append(f"Code version {qs.commit}.")
        bits.append("Settings file found." if from_file else "Settings file not found, so settings can't be saved from here.")
        items.append({"id": "server", "title": "Guardian server", "ok": True, "detail": " ".join(bits),
                      "action": {"kind": "restart", "label": "Restart Guardian"}})
        if pend:
            items.append({"id": "restart", "title": "Saved changes waiting", "ok": False,
                          "detail": f"{len(pend)} saved setting{'s' if len(pend) != 1 else ''} take effect after a restart.",
                          "action": {"kind": "restart", "label": "Restart Guardian"}})

        # ---- DNS listeners
        h = getattr(app.state, "dns_handler", None)
        live = getattr(h, "listeners", None) if h is not None else None
        if not isinstance(live, dict):
            items.append({"id": "dns", "title": "Home DNS filter", "ok": None, "detail": "The DNS filter is not running in this process."})
        else:
            up = sum(1 for v in live.values() if v)
            total = len(live)
            ok = total > 0 and up == total
            down = [k for k, v in live.items() if not v]
            detail = (f"All {total} DNS listeners are answering." if ok else
                      f"{up} of {total} DNS listeners are answering." + (f" Not answering: {', '.join(down)}." if down else ""))
            item = {"id": "dns", "title": "Home DNS filter", "ok": ok, "detail": detail}
            if not ok:
                item["action"] = {"kind": "restart", "label": "Restart Guardian"}
            items.append(item)

        # ---- notifications
        lt = _last_test()
        file_set = bool(saved.get("NTFY_URL"))
        running = bool(getattr(s, "ntfy_url", ""))
        if not file_set and not running:
            items.append({"id": "notifications", "title": "Alerts to your phone", "ok": False,
                          "detail": "Not set up. Add the alert address (ntfy) under Settings and keys.",
                          "action": {"kind": "settings", "key": "NTFY_URL", "label": "Add the alert address"}})
        elif file_set and not running:
            items.append({"id": "notifications", "title": "Alerts to your phone", "ok": False,
                          "detail": "The alert address is saved. Restart Guardian to start sending alerts.",
                          "action": {"kind": "restart", "label": "Restart Guardian"}})
        else:
            if lt and lt.get("sent"):
                ok, detail = True, f"Set up. The last test alert went out {_ago(now - float(lt['ts']))}."
            elif lt:
                ok, detail = False, f"Set up, but the last test alert failed: {lt.get('error') or 'no reason given'}"
            else:
                ok, detail = True, "Set up. Send a test alert to make sure it reaches your phone."
            items.append({"id": "notifications", "title": "Alerts to your phone", "ok": ok, "detail": detail,
                          "action": {"kind": "test_alert", "label": "Send a test alert"}})

        # ---- browser extension
        ext = _devices("extension")
        seen = [r for r in ext if r[2] and now - r[2] < 7 * 86400]
        if seen:
            newest = max(r[2] for r in seen)
            items.append({"id": "extension", "title": "Browser extension", "ok": True,
                          "detail": f"{len(seen)} browser{'s' if len(seen) != 1 else ''} checked in this week, the latest {_ago(now - newest)}.",
                          "action": {"kind": "link_browser", "label": "Link this browser"}})
        else:
            items.append({"id": "extension", "title": "Browser extension", "ok": False,
                          "detail": "No browser has checked in this week." if ext else "No browser is linked yet.",
                          "action": {"kind": "link_browser", "label": "Link this browser"}})

        # ---- desktop sentinel
        agents = _devices("agent")
        recent = [r for r in agents if r[2] and now - r[2] < 86400]
        hook = conn.execute("SELECT h.machine, h.updated FROM agent_hooks h JOIN api_devices d ON d.id=h.device_id "
                            "WHERE d.revoked=0 AND d.kind='agent' ORDER BY h.updated DESC LIMIT 1").fetchone()
        if recent and hook:
            ok, detail = True, f"Checked in {_ago(now - max(r[2] for r in recent))}. Its browser hook is registered from {hook[0]}."
        elif recent:
            ok, detail = False, ("Checked in today, but it has not registered its browser hook yet. "
                                 "It does that when it starts; restart the sentinel on that PC if this stays.")
        elif agents:
            ok, detail = False, "Linked, but it has not checked in for a day. Check that the sentinel is running on that PC."
        else:
            ok, detail = False, "No desktop sentinel is linked yet. Run \"python -m sentinel link\" on the PC to watch."
        items.append({"id": "sentinel", "title": "Desktop sentinel", "ok": ok, "detail": detail,
                      "action": {"kind": "open", "href": "/admin#sentinel", "label": "Open Sentinel"}})

        # ---- phones
        phones = _devices("phone")
        fresh = [r for r in phones if r[2] and now - r[2] < 48 * 3600]
        releases = getattr(app.state, "appupdate", None)
        latest = None
        try:
            latest = releases.latest("arm64-v8a") if releases is not None else None
        except Exception:   # noqa: BLE001
            latest = None
        reported = None
        try:
            row = conn.execute("SELECT build FROM corrections WHERE build<>'' ORDER BY ts DESC LIMIT 1").fetchone()
            reported = row[0] if row else None
        except Exception:   # noqa: BLE001 - corrections not mounted
            reported = None
        if phones:
            parts = [f"{len(phones)} phone{'s' if len(phones) != 1 else ''} linked, {len(fresh)} seen in the last two days."]
        else:
            parts = ["No phone is linked yet."]
        if latest:
            parts.append(f"Published app: {latest['version']} (build {latest['build']}), downloaded {latest['downloads']} time{'s' if latest['downloads'] != 1 else ''}.")
        else:
            parts.append("No app build is published on this server.")
        if reported:
            parts.append(f"Newest build a phone has reported: {reported}.")
        items.append({"id": "phones", "title": "Phones", "ok": bool(fresh) if phones else False, "detail": " ".join(parts),
                      "action": {"kind": "open", "href": "/admin#circle", "label": "Open Circle"}})

        # ---- home protection when away (Part 6: Guardian's own WireGuard tunnel)
        tunnel = getattr(app.state, "tunnel", None)
        if tunnel is not None:
            items.append(await tunnel.quick_item())
        else:
            items.append({"id": "tunnel", "title": "Home protection when away", "ok": None,
                          "detail": "The home tunnel is not part of this server."})

        # ---- HTTPS for the app (Part 9 P1: DuckDNS certificate, guardian_features/certs.py)
        certs = getattr(app.state, "certs", None)
        if certs is not None:
            try:
                items.append(certs.quick_item(saved))
            except Exception:   # noqa: BLE001 - one item must never break the checklist
                log.exception("Could not check HTTPS for the app")
                items.append({"id": "https", "title": "HTTPS for the app", "ok": None,
                              "detail": "HTTPS for the app could not be checked right now."})

        # ---- AI node
        features = getattr(app.state, "features", None)
        ai = getattr(features, "ai", None)
        if ai is None or not getattr(ai, "configured", False):
            items.append({"id": "ai", "title": "AI reader on the home PC", "ok": None,
                          "detail": "Not set up. Guardian's rules answer on their own."})
        else:
            try:
                alive = bool(await asyncio.wait_for(ai.health(), 6))
            except Exception:   # noqa: BLE001
                alive = False
            try:
                where = urlsplit(ai.url).hostname or "the AI node"
            except ValueError:
                where = "the AI node"
            items.append({"id": "ai", "title": "AI reader on the home PC", "ok": alive,
                          "detail": (f"Answering at {where} with model {ai.model}." if alive else
                                     f"Not answering at {where} (model {ai.model}). Guardian's rules keep working; check that Ollama is running.")})

        # ---- optional integrations
        for iid, title, sets in INTEGRATIONS:
            full = [ks for ks in sets if all(saved.get(k) for k in ks)]
            partial = [ks for ks in sets if any(saved.get(k) for k in ks) and not all(saved.get(k) for k in ks)]
            if full:
                ok, detail = True, "Set up."
            elif partial:
                missing = [SETTINGS[k][1] for k in partial[0] if not saved.get(k)]
                ok, detail = False, "Half set up. Still needed: " + ", ".join(missing) + "."
            else:
                ok, detail = None, "Not set up (optional)."
            first_missing = next((k for ks in (partial or sets) for k in ks if not saved.get(k)), sets[0][0])
            item = {"id": iid, "title": title, "ok": ok, "detail": detail}
            if ok is not True:
                item["action"] = {"kind": "settings", "key": first_missing, "label": "Add it"}
            items.append(item)

        # ---- production state (shadow, test allowances, backups), shown right under the server line
        items[1:1] = production_items(qs, s, now)

        # ---- protection certificate
        items.append(certificate_item(features, now))
        return items

    def certificate_item(features, now: float) -> dict:
        base = {"id": "certificate", "title": "Protection certificate"}
        store = getattr(features, "store", None)
        if store is None:
            return {**base, "ok": None, "detail": "The protection certificate is not available on this server."}
        try:
            from ..guardian_features import assurance
            c = assurance._last_card.get("home")
            if not c or now - c.get("generated", 0) > 600:
                c = assurance.card(store, assurance._mounted.get("deps") or {}, "home", write_receipts=False)
        except Exception:   # noqa: BLE001
            log.exception("Could not compute the protection certificate for the checklist")
            return {**base, "ok": None, "detail": "The protection certificate could not be worked out right now."}
        action = {"kind": "open", "href": "/family", "label": "See the certificate"}
        if c.get("verdict") == "CERTIFIED":
            return {**base, "ok": True, "detail": f"Certified. All {len(c.get('checks') or [])} checks pass.", "action": action}
        failing = c.get("failing") or []
        why = " ".join(f"{f['check']}: {f['why']}" for f in failing[:3])
        more = f" And {len(failing) - 3} more." if len(failing) > 3 else ""
        return {**base, "ok": False, "detail": f"Not fully protected yet. {why}{more}".strip(), "action": action}

    qs.checklist = checklist
    return qs
