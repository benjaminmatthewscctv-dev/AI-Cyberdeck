#!/usr/bin/env python3
"""lab.py - sealed labs for pentest / reverse-engineering work, driven by the deck dispatcher.

Phase 1 (air-gapped). An agent never touches the board's own host for this work: it acts only inside a lab, and the
dispatcher is the only door to it. A lab is a Docker container (image `decklab`) run with NO network (--network none)
and as the deck's own user, so nothing it writes is owned by root. One lab per engagement; it is destroyed when the
engagement is closed, but the engagement's folder - the record - stays.

An engagement is a folder under <dir>/ (on the deck's big storage, e.g. the SSD):
    scope.json   {id, name, created, state, container, image, hosts}   (hosts: the allowlist; empty here, used in phase 2)
    work/        bind-mounted into the lab at /work: drop a target in, find the loot here afterwards
    log.jsonl    append-only: one line per lab action (the datalogger's machine copy)
    timeline.md  the same, in plain words, for a human or a bug-bounty writeup

The dispatcher owns the deck's user and owns <dir> (it makes each engagement folder itself, before the mount, so the
bind-mount source is the deck user's, not root's). Docker is reached through an injected `run` callable so the whole
thing can be tested with no Docker present.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid

DEFAULTS = {
    "enabled": False,
    "dir": "~/.local/share/deckdispatch/engagements",
    "image": "decklab:v1",
    "user": "1000:1000",            # the lab runs as the deck user, so /work stays owner-writable
    "network": "none",             # phase 1: air-gapped. Phase 2 swaps this for an internal net + egress gateway.
    "mem": "2g", "cpus": "2",      # the board shares memory with the model: keep a lab modest
    "name_prefix": "decklab-",
    "run_timeout": 600, "run_timeout_max": 1800,
    "get_max": 16000,              # most bytes lab_get returns from a file
    "put_max_mb": 512,             # largest file lab_put copies into a lab
    "keep": 40,                    # engagement folders kept listed
}
STATES = ("open", "closed")
_SLUG = re.compile(r"[^a-z0-9]+")


def slug(name):
    return _SLUG.sub("-", str(name or "").strip().lower()).strip("-")[:40] or "engagement"


class LabError(Exception):
    """a lab operation that failed in a way worth telling the agent about, in plain words"""


class Engagements:
    """the engagements and their labs. Docker is the injected `run`; the clock is injectable for tests."""

    def __init__(self, cfg=None, run=None, clock=time.time):
        c = dict(DEFAULTS, **(cfg or {}))
        self.enabled = bool(c.get("enabled"))
        self.dir = os.path.expanduser(str(c["dir"]))
        self.image = str(c["image"]); self.user = str(c["user"]); self.net = str(c["network"])
        self.mem = str(c["mem"]); self.cpus = str(c["cpus"]); self.prefix = str(c["name_prefix"])
        self.run_timeout = int(c["run_timeout"]); self.run_timeout_max = int(c["run_timeout_max"])
        self.get_max = int(c["get_max"]); self.put_max = int(c["put_max_mb"]) * (1 << 20); self.keep = int(c["keep"])
        self.run = run or self._run
        self.clock = clock
        self.lock = threading.RLock()
        self.engs = {}                                   # id -> metadata (mirror of each scope.json)
        if self.enabled:
            try: os.makedirs(self.dir, exist_ok=True)
            except OSError as e: print("lab: cannot make %s: %s" % (self.dir, e), flush=True)
        self._load()

    # ---- docker, through subprocess (tests inject their own `run`)
    @staticmethod
    def _run(args, timeout=120, stdin=None):
        """run `docker <args>`; -> (returncode, combined output). Never raises for a non-zero exit."""
        try:
            p = subprocess.run(["docker"] + list(args), capture_output=True, text=True, timeout=timeout,
                               input=stdin)
        except subprocess.TimeoutExpired:
            return 124, "timed out after %d s" % timeout
        except OSError as e:
            return 127, "docker not available: %s" % e
        out = (p.stdout or "") + (("\n[stderr]\n" + p.stderr) if p.stderr else "")
        return p.returncode, out.strip()

    # ---- storage
    def _dir(self, eid): return os.path.join(self.dir, eid)

    def _scope_path(self, eid): return os.path.join(self._dir(eid), "scope.json")

    def _save(self, e):
        p = self._scope_path(e["id"])
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p + ".tmp", "w", encoding="utf-8") as f: json.dump(e, f, indent=2)
            os.replace(p + ".tmp", p)
        except OSError as ex: print("lab: could not save %s: %s" % (e["id"], ex), flush=True)
        self.engs[e["id"]] = e

    def _load(self):
        for p in sorted(glob.glob(os.path.join(self.dir, "*", "scope.json"))):
            try:
                with open(p, encoding="utf-8") as f: e = json.load(f)
                if e.get("id"): self.engs[e["id"]] = e
            except (OSError, ValueError): continue

    # ---- the datalogger: every action lands in log.jsonl and timeline.md
    def _log(self, e, kind, detail, result=None):
        rec = {"t": self.clock(), "kind": kind, **detail}
        if result is not None: rec["result"] = result
        d = self._dir(e["id"])
        try:
            with open(os.path.join(d, "log.jsonl"), "a", encoding="utf-8") as f: f.write(json.dumps(rec) + "\n")
        except OSError: pass
        line = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(rec["t"]))
        if kind == "run": line += "  $ " + str(detail.get("command", ""))[:300]
        elif kind == "put": line += "  + brought in %s (%s bytes)" % (detail.get("name", ""), detail.get("bytes", "?"))
        elif kind == "get": line += "  > read %s (%s bytes)" % (detail.get("name", ""), detail.get("bytes", "?"))
        elif kind == "note": line += "  # " + str(detail.get("text", ""))[:400]
        else: line += "  [%s] %s" % (kind, json.dumps(detail)[:200])
        if isinstance(result, dict) and "exit" in result: line += "   (exit %s)" % result.get("exit")
        try:
            with open(os.path.join(d, "timeline.md"), "a", encoding="utf-8") as f: f.write(line + "\n")
        except OSError: pass

    # ---- lifecycle
    def _require(self):
        if not self.enabled: raise LabError("labs are not enabled on this deck")

    def open(self, name):
        """make an engagement and start its (air-gapped) lab. -> the engagement."""
        self._require()
        with self.lock:
            eid = time.strftime("%Y%m%d", time.localtime(self.clock())) + "_" + slug(name) + "_" + uuid.uuid4().hex[:4]
            d = self._dir(eid); work = os.path.join(d, "work")
            os.makedirs(work, exist_ok=True)                        # made by the deck user, BEFORE the mount, so it is not root's
            e = {"id": eid, "name": str(name)[:80], "created": self.clock(), "state": "open",
                 "container": self.prefix + eid, "image": self.image, "network": self.net, "hosts": [], "events": 0}
            self._save(e)
            rc, out = self.run(["run", "-d", "--name", e["container"], "--network", self.net,
                                "--user", self.user, "--memory", self.mem, "--cpus", self.cpus,
                                "-v", work + ":/work", "-w", "/work", self.image, "sleep", "infinity"], timeout=120)
            if rc != 0:
                e["state"] = "failed"; e["error"] = out[-400:]; self._save(e)
                raise LabError("could not start the lab (image %s): %s" % (self.image, out[-300:]))
            e["started"] = self.clock(); self._log(e, "open", {"name": e["name"], "image": self.image, "network": self.net}); self._save(e)
            return e

    def get(self, eid):
        e = self.engs.get(str(eid))
        if not e: raise LabError("no such engagement: %s" % eid)
        return e

    def current(self):
        live = [e for e in self.engs.values() if e.get("state") == "open"]
        return sorted(live, key=lambda e: e.get("created") or 0)[-1] if live else None

    def list(self):
        return sorted(self.engs.values(), key=lambda e: e.get("created") or 0, reverse=True)[:max(1, self.keep)]

    def close(self, eid):
        e = self.get(eid)
        with self.lock:
            rc, out = self.run(["rm", "-f", e["container"]], timeout=90)
            e["state"] = "closed"; e["closed"] = self.clock()
            self._log(e, "close", {"removed": rc == 0, "detail": out[-200:] if rc else ""}); self._save(e)
        return e

    def _alive(self, e):
        rc, out = self.run(["inspect", "-f", "{{.State.Running}}", e["container"]], timeout=20)
        return rc == 0 and out.strip() == "true"

    # ---- the tools an agent uses, always against one engagement
    def lab_run(self, eid, command, timeout=None):
        e = self.get(eid)
        if e.get("state") != "open": raise LabError("this engagement is closed; open a new one")
        if not str(command or "").strip(): raise LabError("no command given")
        try: t = max(1, min(self.run_timeout_max, int(float(timeout)))) if timeout else self.run_timeout
        except (TypeError, ValueError): t = self.run_timeout
        if not self._alive(e): raise LabError("the lab container is not running (it may have been removed); open a new engagement")
        rc, out = self.run(["exec", e["container"], "bash", "-lc", str(command)], timeout=t + 15)
        res = {"ok": rc == 0, "exit": rc, "output": out[-8000:]}
        e["events"] = int(e.get("events", 0)) + 1; self._log(e, "run", {"command": str(command)}, res); self._save(e)
        return res

    def lab_put(self, eid, path):
        """copy a file from the deck into the lab's /work (so a target binary can be analysed)."""
        e = self.get(eid)
        if e.get("state") != "open": raise LabError("this engagement is closed; open a new one")
        src = os.path.expanduser(str(path))
        if not os.path.isfile(src): raise LabError("%s is not a file on the deck" % path)
        size = os.path.getsize(src)
        if size > self.put_max: raise LabError("%s is %.0f MB; the limit is %d MB" % (path, size / 1e6, self.put_max >> 20))
        name = os.path.basename(src) or "file"
        dest = os.path.join(self._dir(e["id"]), "work", name)
        shutil.copy2(src, dest)
        self._log(e, "put", {"name": name, "from": src, "bytes": size}); self._save(e)
        return {"ok": True, "name": name, "lab_path": "/work/" + name, "bytes": size}

    def lab_get(self, eid, path):
        """read a file the lab produced, from /work. Text is returned; otherwise a hexdump-ish preview and its size."""
        e = self.get(eid)
        name = os.path.basename(str(path).lstrip("/").replace("work/", "", 1)) or str(path)
        full = os.path.join(self._dir(e["id"]), "work", name)
        if not os.path.isfile(full): raise LabError("/work/%s is not there (lab_run 'ls -la /work' to see what is)" % name)
        size = os.path.getsize(full)
        with open(full, "rb") as f: raw = f.read(self.get_max + 1)
        self._log(e, "get", {"name": name, "bytes": size}); self._save(e)
        try:
            text = raw[:self.get_max].decode("utf-8"); binary = False
        except UnicodeDecodeError:
            text = raw[:2000].hex(); binary = True
        return {"ok": True, "name": name, "bytes": size, "binary": binary,
                "text": text, "truncated": size > self.get_max}

    def note(self, eid, text):
        e = self.get(eid); self._log(e, "note", {"text": str(text)[:1000]}); return {"ok": True}

    def view(self, e):
        return {k: e.get(k) for k in ("id", "name", "created", "state", "image", "network", "hosts", "events", "error")}
