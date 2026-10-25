"""Download guard: what a downloaded file is, and whether it is safe to keep.

Pure analysis, no I/O beyond reading the file, so it is testable: the slow or environment-specific checks
(Windows Defender, hash reputation, Authenticode) are injected callables with safe defaults.

A verdict is {score 0-100, verdict safe|caution|danger, kind, findings:[{what, detail, weight}], advice,
expected_hosts:[...]} where expected_hosts is every web address found inside the file plus where it came
from: the baseline the first-day watch compares real connections against.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path
from typing import Callable, Optional

# ---------------------------------------------------------------- file types by content
MAGIC = [
    (b"MZ", "exe"), (b"\x7fELF", "elf"), (b"PK\x03\x04", "zip"), (b"Rar!\x1a\x07", "rar"),
    (b"7z\xbc\xaf\x27\x1c", "7z"), (b"%PDF", "pdf"), (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "ole"),
    (b"ID3", "mp3"), (b"\xff\xfb", "mp3"), (b"\xff\xf3", "mp3"), (b"\xff\xf2", "mp3"),
    (b"fLaC", "flac"), (b"OggS", "ogg"), (b"RIFF", "riff"), (b"\x89PNG", "png"), (b"\xff\xd8\xff", "jpg"),
    (b"GIF8", "gif"), (b"\x1f\x8b", "gzip"), (b"BM", "bmp"), (b"{\\rtf", "rtf"), (b"<?xml", "xml"),
    (b"\xef\xbb\xbf", "text"), (b"#!", "script"), (b"<!DOCTYPE", "html"), (b"<html", "html"),
]
EXT_KIND = {
    ".exe": "exe", ".scr": "exe", ".com": "exe", ".pif": "exe", ".cpl": "exe", ".dll": "exe", ".sys": "exe",
    ".msi": "installer", ".msix": "installer", ".appx": "installer", ".msp": "installer",
    ".zip": "zip", ".rar": "rar", ".7z": "7z", ".gz": "gzip", ".tgz": "gzip", ".tar": "tar", ".iso": "iso", ".img": "iso",
    ".pdf": "pdf", ".doc": "ole", ".xls": "ole", ".ppt": "ole",
    ".docx": "zip", ".docm": "zip", ".xlsx": "zip", ".xlsm": "zip", ".pptx": "zip", ".pptm": "zip",
    ".mp3": "mp3", ".flac": "flac", ".ogg": "ogg", ".wav": "riff", ".avi": "riff", ".mp4": "mp4", ".m4a": "mp4",
    ".mov": "mp4", ".mkv": "mkv", ".webm": "mkv",
    ".png": "png", ".jpg": "jpg", ".jpeg": "jpg", ".gif": "gif", ".bmp": "bmp", ".webp": "riff",
    ".ps1": "script", ".bat": "script", ".cmd": "script", ".vbs": "script", ".vbe": "script", ".js": "script",
    ".jse": "script", ".wsf": "script", ".wsh": "script", ".hta": "script", ".reg": "script", ".lnk": "shortcut",
    ".jar": "zip", ".apk": "zip", ".py": "script", ".sh": "script",
    ".txt": "text", ".csv": "text", ".rtf": "rtf", ".html": "html", ".htm": "html", ".xml": "xml", ".json": "text",
}
EXECUTABLE_KINDS = {"exe", "elf", "installer", "script", "shortcut"}
MEDIA_KINDS = {"mp3", "flac", "ogg", "riff", "mp4", "mkv", "png", "jpg", "gif", "bmp"}
DANGEROUS_INNER = re.compile(r"\.(exe|scr|com|pif|cpl|bat|cmd|vbs|vbe|js|jse|wsf|hta|ps1|msi|lnk|jar|reg|dll)$", re.I)
RTL = "\u202e"
URL_RE = re.compile(rb"(?:https?://|wss?://)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+)(?::\d{2,5})?(?:/[^\s\"'<>\x00-\x1f]{0,200})?", re.I)
HOST_RE = re.compile(rb"\b((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.){1,4}(?:com|net|org|io|co|info|biz|xyz|top|ru|cn|me|app|dev|cloud|online|site|link|click|icu|vip|live|shop|us|uk|de|fr|nl|ca)(?:\.[a-z]{2})?)\b", re.I)
IP_RE = re.compile(rb"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")
SUSPICIOUS_API = {
    b"VirtualAllocEx": "writes into other programs", b"WriteProcessMemory": "writes into other programs",
    b"CreateRemoteThread": "injects code into other programs", b"SetWindowsHookEx": "can watch every keystroke",
    b"GetAsyncKeyState": "can watch every keystroke", b"keybd_event": "fakes typing",
    b"URLDownloadToFile": "downloads more files", b"WinExec": "runs other programs", b"ShellExecute": "runs other programs",
    b"IsDebuggerPresent": "hides from analysis", b"CryptEncrypt": "encrypts data (ransomware do this)",
    b"AdjustTokenPrivileges": "raises its own privileges", b"RegSetValueEx": "changes Windows settings",
    b"NetUserAdd": "adds Windows accounts", b"OpenClipboard": "reads the clipboard",
}
CRADLE_RE = re.compile(
    rb"(Invoke-WebRequest|iwr\s|Invoke-Expression|\bIEX\b|DownloadString|DownloadFile|certutil\s+-urlcache|bitsadmin|mshta|"
    rb"-enc(odedcommand)?\s|FromBase64String|curl\s[^\n]*\|\s*(sh|bash)|wget\s[^\n]*\|\s*(sh|bash)|rundll32|regsvr32\s+/s|"
    rb"wscript\.shell|schtasks\s+/create|reg\s+add\s+HK|vssadmin\s+delete|powershell\s+-w\s+hidden|-WindowStyle\s+Hidden)", re.I)
PDF_RE = re.compile(rb"/(JavaScript|JS|Launch|OpenAction|EmbeddedFile|AA|RichMedia)\b")
MAX_READ = 64 * 1024 * 1024    # strings and signature scans look at up to 64 MB


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def detect_kind(head: bytes, name: str) -> tuple[str, str]:
    """(kind by content, kind the name claims). 'unknown' when the content matches nothing known."""
    by_content = "unknown"
    for sig, kind in MAGIC:
        if head.startswith(sig):
            by_content = kind
            break
    if by_content == "zip" and len(head) > 30:
        # Office / jar / apk are zips: the name decides, content agrees
        pass
    if by_content == "unknown" and head and all(32 <= b < 127 or b in (9, 10, 13) for b in head[:512]):
        by_content = "text"
    ext = Path(name.lower()).suffix
    return by_content, EXT_KIND.get(ext, "unknown")


def entropy(data: bytes) -> float:
    if not data:
        return 0.0
    counts = [0] * 256
    for b in data:
        counts[b] += 1
    n = len(data)
    return -sum(c / n * math.log2(c / n) for c in counts if c)


def registered(host: str) -> str:
    try:
        from . import domains
        return domains.registered_domain(host) or host
    except Exception:  # noqa: BLE001 - standalone use
        parts = host.lower().split(".")
        return ".".join(parts[-2:]) if len(parts) >= 2 else host


# ---------------------------------------------------------------- environment-specific checks (injected)
def defender_scan(path: Path, timeout: int = 180) -> Optional[dict]:
    """Windows Defender on one file, no remediation. None when Defender is not available."""
    exe = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Windows Defender" / "MpCmdRun.exe"
    if not exe.exists():
        return None
    try:
        r = subprocess.run([str(exe), "-Scan", "-ScanType", "3", "-File", str(path), "-DisableRemediation"],
                           capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = (r.stdout or "") + (r.stderr or "")
    threats = re.findall(r"Threat\s+:\s*(.+)|found\s+(\d+)\s+threats", out, re.I)
    names = [a for a, _ in threats if a]
    found = r.returncode == 2 or any(int(b) > 0 for _, b in threats if b)
    return {"found": found, "names": names[:5], "code": r.returncode}


def authenticode(path: Path, timeout: int = 60) -> Optional[dict]:
    """Signature status via PowerShell: {status, signer}. None off Windows or on failure."""
    if os.name != "nt":
        return None
    cmd = ("$s = Get-AuthenticodeSignature -LiteralPath '" + str(path).replace("'", "''") +
           "'; @{status=[string]$s.Status; signer=$(if ($s.SignerCertificate) { $s.SignerCertificate.Subject } else { '' })} | ConvertTo-Json -Compress")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True, text=True, timeout=timeout)
        d = json.loads(r.stdout.strip() or "{}")
        return {"status": d.get("status", ""), "signer": d.get("signer", "")}
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def malwarebazaar_reputation(sha256: str, timeout: float = 8.0) -> Optional[dict]:
    """MalwareBazaar (abuse.ch): {known_bad, family}. None when offline or unauthorised.

    Since 2024 the API requires an auth key; set MALWAREBAZAAR_KEY (free from auth.abuse.ch) and it is sent
    as the Auth-Key header. Without a key the lookup is still attempted but a 401 just fails soft (None), so
    the rest of the analysis is unaffected."""
    try:
        import httpx
        key = os.environ.get("MALWAREBAZAAR_KEY", "").strip()
        headers = {"Auth-Key": key} if key else {}
        r = httpx.post("https://mb-api.abuse.ch/api/v1/", data={"query": "get_info", "hash": sha256},
                       headers=headers, timeout=timeout)
        if r.status_code in (401, 403):            # no/!valid key: reputation is best effort, fail soft
            return None
        d = r.json()
        if d.get("query_status") == "ok" and d.get("data"):
            return {"known_bad": True, "family": d["data"][0].get("signature") or "malware", "sources": ["MalwareBazaar"]}
        return {"known_bad": False, "family": None, "sources": ["MalwareBazaar"]}
    except Exception:  # noqa: BLE001 - reputation is best effort
        return None


METADEFENDER_URL = "https://api.metadefender.com/v4/hash/{hash}"
HASH_RE = re.compile(r"^(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")


def parse_metadefender(status: int, data: Optional[dict]) -> Optional[dict]:
    """OPSWAT MetaDefender Cloud hash lookup -> {known_bad, suspicious, family, detections, engines, sources}.
    404 = MetaDefender has never seen the file (not a verdict). None = no usable answer."""
    if status == 404:
        return {"known_bad": False, "suspicious": False, "family": None, "detections": 0, "engines": 0,
                "unknown": True, "sources": ["MetaDefender"]}
    if status != 200 or not isinstance(data, dict):
        return None
    sr = data.get("scan_results") or {}
    try:
        detected = int(sr.get("total_detected_avs") or 0)
        engines = int(sr.get("total_avs") or 0)
        code = int(sr.get("scan_all_result_i") if sr.get("scan_all_result_i") is not None else -1)
    except (TypeError, ValueError):
        return None
    mf = data.get("malware_family")
    family = data.get("threat_name") or (mf.get("name") if isinstance(mf, dict) else mf) or None
    known_bad = code == 1 or detected >= 3
    return {"known_bad": known_bad, "suspicious": not known_bad and (code == 2 or detected >= 1),
            "family": (family or "malware") if known_bad else family, "detections": detected, "engines": engines,
            "sources": ["MetaDefender"]}


def metadefender_reputation(sha256: str, timeout: float = 8.0, key: str | None = None, transport=None) -> Optional[dict]:
    """MetaDefender Cloud hash lookup with the owner's METADEFENDER_KEY. None when no key, offline or refused."""
    key = (key if key is not None else os.environ.get("METADEFENDER_KEY", "")).strip()
    if not key or not HASH_RE.match(sha256 or ""):
        return None
    try:
        import httpx
        with httpx.Client(transport=transport, timeout=timeout) as c:
            r = c.get(METADEFENDER_URL.format(hash=sha256.lower()), headers={"apikey": key})
        if r.status_code in (401, 403, 429):
            return None
        try:
            data = r.json()
        except ValueError:
            data = None
        return parse_metadefender(r.status_code, data)
    except Exception:  # noqa: BLE001 - reputation is best effort
        return None


def combine_reputation(*reps: Optional[dict]) -> Optional[dict]:
    """Several hash lookups -> one {known_bad, suspicious, family, detections, engines, sources}. None if all None."""
    got = [r for r in reps if r]
    if not got:
        return None
    bad = [r for r in got if r.get("known_bad")]
    return {"known_bad": bool(bad), "suspicious": not bad and any(r.get("suspicious") for r in got),
            "family": next((r.get("family") for r in bad if r.get("family")), None) if bad else None,
            "detections": max((int(r.get("detections") or 0) for r in got), default=0),
            "engines": max((int(r.get("engines") or 0) for r in got), default=0),
            "sources": [x for r in got for x in (r.get("sources") or [])]}


def hash_reputation(sha256: str, timeout: float = 8.0) -> Optional[dict]:
    """Every hash lookup Guardian has keys for: MalwareBazaar, plus MetaDefender when METADEFENDER_KEY is set
    (Part 8, the owner's optional key). {known_bad, suspicious, family, detections, engines, sources} or None."""
    return combine_reputation(malwarebazaar_reputation(sha256, timeout), metadefender_reputation(sha256, timeout))


# ---------------------------------------------------------------- the analysis
def analyze(path: Path, name: str | None = None, origin_url: str = "", *, site_verdict: Callable[[str], Optional[dict]] | None = None,
            is_popular: Callable[[str], bool] | None = None, defender: Callable[[Path], Optional[dict]] = defender_scan,
            signature: Callable[[Path], Optional[dict]] = authenticode, reputation: Callable[[str], Optional[dict]] = hash_reputation) -> dict:
    path = Path(path)
    name = name or path.name
    size = path.stat().st_size
    with open(path, "rb") as f:
        head = f.read(4096)
    kind, claimed = detect_kind(head, name)
    findings: list[dict] = []
    add = lambda what, detail, weight: findings.append({"what": what, "detail": detail, "weight": weight})
    hosts: set[str] = set()
    hard = False

    # -- the name ------------------------------------------------------------------------------------
    low = name.lower()
    if RTL in name:
        add("Disguised name", "The name contains a hidden right-to-left character that makes the real extension look different.", 60)
        hard = True
    parts = low.rsplit(".", 2)
    if len(parts) == 3 and "." + parts[1] in EXT_KIND and EXT_KIND["." + parts[1]] in MEDIA_KINDS | {"pdf", "text", "zip"} and EXT_KIND.get("." + parts[2]) in EXECUTABLE_KINDS:
        add("Double extension", f"'{name}' looks like a {parts[1].upper()} file but it is really a program ({parts[2]}).", 55)
        hard = True
    if size == 0:
        add("Empty file", "There is nothing in it.", 10)

    # -- what it really is vs what it says ---------------------------------------------------------
    real_exec = kind in EXECUTABLE_KINDS
    if claimed in MEDIA_KINDS | {"pdf", "text"} and real_exec:
        add("Not what it claims", f"It is named like a {claimed.upper()} but the content is a program. This is how malware hides as a song or document.", 70)
        hard = True
    elif claimed != "unknown" and kind != "unknown" and claimed != kind and not (claimed == "zip" and kind == "zip") \
            and not (claimed in ("mp4", "mkv") and kind in ("mp4", "mkv", "riff", "unknown")) and not (claimed == "mp3" and kind in ("mp3",)) \
            and kind not in ("text", "xml", "html"):
        add("Type mismatch", f"Named as {claimed} but the content looks like {kind}.", 25)

    # -- executables -----------------------------------------------------------------------------------
    data = b""
    if size <= MAX_READ:
        data = path.read_bytes()
    else:
        with open(path, "rb") as f:
            data = f.read(MAX_READ)

    if kind in ("exe", "elf") or claimed in ("exe", "installer"):
        sig = signature(path) if signature else None
        if sig is None:
            add("Signature unknown", "Could not check who published this program.", 10)
        elif sig.get("status") == "Valid":
            signer = sig.get("signer", "")
            cn = re.search(r"CN=([^,]+)", signer)
            add("Signed", f"Published by {cn.group(1).strip() if cn else 'a verified publisher'}.", -15)
            for m in re.finditer(r"O=([^,]+)", signer):
                pass
        else:
            add("Not signed", "No valid publisher signature. Legitimate installers are almost always signed.", 30)
        found = sorted({k.decode() for k in SUSPICIOUS_API if k in data})
        if found:
            risky = [f"{k} ({SUSPICIOUS_API[k.encode()]})" for k in found[:6]]
            add("Suspicious abilities", "Uses functions seen in spyware or remote-control tools: " + "; ".join(risky), min(45, 12 * len(found)))
        if b"UPX" in data[:4096] or entropy(data[-min(len(data), 1 << 20):]) > 7.6:
            add("Packed or encrypted", "The program's contents are scrambled, which makes it harder to inspect (common in malware).", 20)

    # -- scripts, shortcuts --------------------------------------------------------------------------
    if kind == "script" or claimed in ("script", "shortcut"):
        add("Script file", "Scripts run commands on your PC the moment they are opened. Downloads of this kind are rarely legitimate for home use.", 40)
        hits = sorted({m.group(1).decode(errors="replace") for m in CRADLE_RE.finditer(data[:2_000_000])})
        if hits:
            add("Downloads and runs code", "The script fetches or hides commands: " + ", ".join(hits[:5]), min(45, 20 + 10 * len(hits)))
            hard = True
    if claimed == "shortcut":
        add("Shortcut file", "A .lnk can run any command when double-clicked.", 25)

    # -- archives --------------------------------------------------------------------------------------
    if kind == "zip" and zipfile.is_zipfile(path):
        try:
            with zipfile.ZipFile(path) as z:
                infos = z.infolist()
                names = [i.filename for i in infos]
                inner_exec = [n for n in names if DANGEROUS_INNER.search(n)]
                nested = [n for n in names if n.lower().endswith((".zip", ".rar", ".7z"))]
                encrypted = any(i.flag_bits & 0x1 for i in infos)
                total = sum(i.file_size for i in infos)
                if "vbaProject.bin" in " ".join(names) or any(n.endswith("vbaProject.bin") for n in names):
                    add("Office macros", "This document contains macros, which can run programs when the file is opened. Only open it if you were expecting it.", 50)
                elif claimed == "zip" and low.endswith((".docx", ".xlsx", ".pptx")):
                    add("Office document", "No macros found.", -5)
                if inner_exec and not low.endswith((".jar", ".apk")):
                    add("Programs inside", f"The archive contains {len(inner_exec)} program/script file(s): " + ", ".join(Path(n).name for n in inner_exec[:4]), 45)
                if nested:
                    add("Archive inside an archive", "Nesting is often used to slip past scanners.", 15)
                if encrypted:
                    add("Password-protected", "Scanners cannot look inside; malware is often sent this way.", 25)
                if size and total > 200 * size and total > 100 * 1024 * 1024:
                    add("Decompression bomb", "It expands to far more than its size.", 50)
                    hard = True
                for i in infos[:200]:
                    try:
                        if not i.is_dir() and i.file_size < 4 * 1024 * 1024:
                            hosts.update(h.decode().lower() for h in URL_RE.findall(z.read(i)) if h)
                    except Exception:  # noqa: BLE001
                        break
        except (zipfile.BadZipFile, RuntimeError):
            add("Damaged archive", "The archive could not be read.", 10)
    elif kind in ("gzip",) or claimed == "tar":
        try:
            with tarfile.open(path) as t:
                names = t.getnames()
                inner_exec = [n for n in names if DANGEROUS_INNER.search(n) or n.endswith(".sh")]
                if inner_exec:
                    add("Programs inside", f"The archive contains {len(inner_exec)} program/script file(s).", 40)
        except (tarfile.TarError, OSError):
            pass
    elif kind in ("rar", "7z") or claimed in ("rar", "7z", "iso"):
        add("Cannot look inside", f"{kind.upper() if kind != 'unknown' else claimed.upper()} archives are not inspected here. Treat it with care unless you expected it.", 20)

    # -- documents -------------------------------------------------------------------------------------
    if kind == "ole":
        if re.search(rb"VBA|Macros|_VBA_PROJECT", data[:MAX_READ]):
            add("Office macros", "This older-format document contains macros.", 50)
        else:
            add("Older Office format", "Can carry macros; none were seen.", 10)
    if kind == "pdf":
        tags = sorted({m.group(1).decode() for m in PDF_RE.finditer(data)})
        if tags:
            add("Active PDF content", "The PDF has scripts or launch actions (" + ", ".join(tags[:4]) + "), unusual for a normal document.", 45)
        else:
            add("PDF", "No scripts or launch actions inside.", -5)

    # -- media: the song example ----------------------------------------------------------------------
    if kind in MEDIA_KINDS and claimed in MEDIA_KINDS:
        tail_start = 4096
        if data.find(b"MZ\x90\x00", tail_start) != -1 or data.find(b"PE\x00\x00", tail_start) != -1:
            add("Program hidden inside", "A Windows program is embedded in this media file.", 60)
            hard = True
        elif data.find(b"PK\x03\x04", tail_start) != -1 and kind not in ("mp4", "mkv"):
            add("Archive hidden inside", "An archive is embedded in this media file.", 35)
        else:
            add("Media file", f"A normal {kind.upper()} file; nothing executable in it.", -10)

    # -- web addresses inside it: the baseline for the first-day watch ---------------------------
    for m in URL_RE.finditer(data):
        hosts.add(m.group(1).decode(errors="replace").lower())
    if kind in ("exe", "elf", "script") or claimed in ("exe", "installer", "script"):
        for m in HOST_RE.finditer(data):
            hosts.add(m.group(1).decode(errors="replace").lower())
    ips = sorted({m.group(0).decode() for m in IP_RE.finditer(data) if not m.group(0).startswith(("0.", "127.", "255."))})[:20]
    hosts = {h for h in hosts if not h.endswith((".dll", ".exe")) and len(h) < 120}
    if origin_url:
        m = re.match(r"^\w+://([^/:]+)", origin_url)
        if m:
            hosts.add(m.group(1).lower())
    bad_hosts = []
    for h in sorted(hosts):
        v = site_verdict(h) if site_verdict else None
        if v and (v.get("action") in ("block", "hold") or int(v.get("score", 0)) >= 70):
            bad_hosts.append(h)
    if bad_hosts:
        add("Talks to a known scam address", "Contains links to: " + ", ".join(bad_hosts[:4]), 60)
        hard = True
    if ips and (kind in ("exe", "elf", "script") or claimed in ("exe", "installer", "script")):
        add("Raw internet addresses inside", "Programs that connect to bare IP addresses instead of names often avoid being traced: " + ", ".join(ips[:3]), 20)

    # -- reputation and Defender -----------------------------------------------------------------------
    digest = sha256_of(path)
    rep = reputation(digest) if reputation else None
    if rep and rep.get("known_bad"):
        add("Known malware", f"This exact file is on a malware list ({rep.get('family') or 'malware'}).", 100)
        hard = True
    elif rep and rep.get("suspicious"):
        add("Flagged by a few virus scanners", f"{rep.get('detections') or 'Some'} of {rep.get('engines') or 'the'} "
            "virus scanners that checked this exact file flagged it.", 30)
    d = defender(path) if defender else None
    if d is None:
        add("Antivirus", "Windows Defender was not available for this check.", 0)
    elif d.get("found"):
        add("Antivirus hit", "Windows Defender flagged it: " + (", ".join(d.get("names") or []) or "threat found"), 100)
        hard = True
    else:
        add("Antivirus", "Windows Defender found nothing.", -5)

    score = max(0, min(100, sum(f["weight"] for f in findings)))
    if hard:
        score = max(score, 70)
    verdict = "danger" if score >= 70 else "caution" if score >= 40 else "safe"
    advice = {
        "danger": "Delete it. If you were told to download this by someone on the phone or in a message, that was the scam.",
        "caution": "Only keep it if you know exactly where it came from and expected it. When in doubt, delete and ask your circle.",
        "safe": "Nothing stood out. Keep it if you were expecting it.",
    }[verdict]
    return {"name": name, "size": size, "sha256": digest, "kind": kind, "claimed": claimed, "score": score, "verdict": verdict,
            "findings": sorted(findings, key=lambda f: -f["weight"]), "advice": advice,
            "expected_hosts": sorted({registered(h) for h in hosts})[:200], "ips": ips, "hard": hard}


# ---------------------------------------------------------------- quarantine helpers (Windows-aware)
def quarantine(src: Path, qdir: Path, scan_id: int, origin_url: str = "") -> Path:
    """Move the file under qdir/<scan_id>/, mark it as from the internet and deny execution (icacls)."""
    dest_dir = qdir / str(scan_id)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    shutil.move(str(src), str(dest))
    if os.name == "nt":
        try:
            with open(str(dest) + ":Zone.Identifier", "w") as z:          # Mark of the Web: SmartScreen applies if kept
                z.write("[ZoneTransfer]\r\nZoneId=3\r\n" + (f"HostUrl={origin_url}\r\n" if origin_url else ""))
        except OSError:
            pass
        subprocess.run(["icacls", str(dest), "/deny", "*S-1-1-0:(X)"], capture_output=True, timeout=30)
    return dest


def release(dest: Path, back_to: Path) -> Path:
    """Keep: allow execution again and move it back where it was downloaded."""
    if os.name == "nt":
        subprocess.run(["icacls", str(dest), "/remove:d", "*S-1-1-0"], capture_output=True, timeout=30)
    back_to.mkdir(parents=True, exist_ok=True)
    target = back_to / dest.name
    if target.exists():
        target = back_to / f"{dest.stem} (checked){dest.suffix}"
    shutil.move(str(dest), str(target))
    try:
        dest.parent.rmdir()
    except OSError:
        pass
    return target


def destroy(dest: Path) -> None:
    try:
        dest.unlink(missing_ok=True)
        dest.parent.rmdir()
    except OSError:
        pass
