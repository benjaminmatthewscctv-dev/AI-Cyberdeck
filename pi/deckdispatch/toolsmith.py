#!/usr/bin/env python3
"""Tools the dispatcher's agent builds for itself.

A small model wastes its steps working the same job out again from bare shell commands. A built tool is that job kept:
a name, one sentence on when to use it, its arguments, and a bash script. It sits in the agent's tool list beside the
built-in ones, so the next request is one call.

Two ways one gets made:
  the agent calls make_tool itself, mid-task;
  the toolsmith: after a task that took several commands, a second short pass of the model is shown the request and the
  commands that worked, and writes a tool from them (or says the job was a one-off).

A built tool is a shell script run as the deck's user, exactly what run_command already is; it has the same scope
("full") and so the same approval rules. Each is one JSON file under <data>/tools, which the owner can read or delete.
"""
import json
import os
import re
import subprocess
import threading
import time

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,31}$")
ARG_RE = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
# an argument reaches the script as an environment variable of the same name: these would break the shell or mislead it
ARG_TAKEN = {"path", "home", "user", "shell", "pwd", "ifs", "term", "lang", "env", "ps1", "uid", "tmpdir", "timeout"}
DEFAULTS = {"enabled": False, "auto": True, "max": 24, "min_commands": 2, "timeout": 120, "script_max": 4000}

SMITH = """You build reusable tools for an assistant that runs on %s. You are shown one request its owner made and the shell commands that got it done.
If the same kind of request is likely to come again, write ONE tool that does it in a single call. Reply with only a JSON object:
{"name": "lower_snake_case, 3 to 32 characters", "description": "one sentence: what it does and when to use it", "args": {"arg_name": "what it is"}, "script": "a bash script"}
Rules:
- Keep only the commands that mattered; leave out the dead ends and the searching.
- An argument reaches the script as an environment variable of the same name: use "$arg_name". No arguments ("args": {}) is best when the job is always the same.
- The script must be safe to run again, print what it found or did, and finish within two minutes. No sudo.
- Name it for the job, not for this one request.
If the request was a one-off, or a tool that already exists covers it, reply {"skip": true}."""


class ToolError(ValueError):
    pass


def parse_args(args):
    """{name: meaning} from a dict, or from the written form a small model manages: 'host: the host to check; count: how many'"""
    if not args: return {}
    if isinstance(args, str):
        s = args.strip()
        if s.startswith("{"):
            try: args = json.loads(s)
            except ValueError: raise ToolError("args is not valid JSON; write it as 'name: meaning; name: meaning'")
        else:
            args = {}
            for part in re.split(r"[;\n]+", s):
                if not part.strip(): continue
                k, _, v = part.partition(":")
                args[k.strip()] = v.strip() or k.strip()
    if not isinstance(args, dict): raise ToolError("args must be names with their meanings")
    out = {}
    for k, v in args.items():
        k = str(k).strip().lower()
        if not ARG_RE.match(k) or k in ARG_TAKEN: raise ToolError("'%s' cannot be an argument name: use a short lower_snake_case word" % k)
        out[k] = str(v or k)[:160]
    if len(out) > 6: raise ToolError("at most 6 arguments")
    return out


def reply_json(text):
    """the JSON object in a model's reply, whatever it wrapped it in; None when there is none"""
    s = re.sub(r"(?s)<think>.*?</think>", "", text or "")
    a, b = s.find("{"), s.rfind("}")
    if a < 0 or b <= a: return None
    try: j = json.loads(s[a:b + 1])
    except ValueError: return None
    return j if isinstance(j, dict) else None


class Workshop:
    """the built tools: kept on disk, checked before they are kept, run on request"""

    def __init__(self, cfg=None, data="~/.local/share/deckdispatch", reserved=(), check=None):
        c = dict(DEFAULTS, **(cfg or {}))
        self.enabled = bool(c["enabled"]); self.auto = bool(c["auto"]); self.max = int(c["max"]); self.min_commands = int(c["min_commands"])
        self.timeout = int(c["timeout"]); self.script_max = int(c["script_max"])
        self.dir = os.path.join(os.path.expanduser(data), "tools"); self.reserved = set(reserved)
        self.check = check or self._bash_n; self.lock = threading.RLock(); self.tools = {}
        if self.enabled:
            os.makedirs(self.dir, exist_ok=True); self._load()

    def _load(self):
        for f in sorted(os.listdir(self.dir)):
            if not f.endswith(".json"): continue
            try:
                with open(os.path.join(self.dir, f), encoding="utf-8") as fh: t = json.load(fh)
            except (OSError, ValueError): continue
            if NAME_RE.match(str(t.get("name") or "")) and t.get("script") and t["name"] not in self.reserved: self.tools[t["name"]] = t

    def _file(self, name, ext=".json"): return os.path.join(self.dir, name + ext)

    def _save(self, t):
        tmp = self._file(t["name"]) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f: json.dump(t, f, indent=1)
        os.replace(tmp, self._file(t["name"]))

    @staticmethod
    def _bash_n(script):
        """'' when bash can parse the script, else what it objected to"""
        try: p = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as e: return str(e)[:200]
        return "" if p.returncode == 0 else (p.stderr or "does not parse").strip()[:300]

    # ---- what the agent is shown
    def specs(self):
        """[(name, description, {arg: meaning})]"""
        with self.lock: return [(t["name"], t["description"], dict(t.get("args") or {})) for t in self.tools.values()]

    def has(self, name): return name in self.tools

    def view(self):
        with self.lock: return [dict(t) for t in sorted(self.tools.values(), key=lambda t: t.get("made") or 0)]

    # ---- making and forgetting
    def make(self, name, description, script, args=None, by="agent", task=None):
        if not self.enabled: raise ToolError("tool building is off on this deck")
        name = str(name or "").strip().lower().replace("-", "_").replace(" ", "_")
        if not NAME_RE.match(name): raise ToolError("the name must be lower_snake_case, 3 to 32 characters")
        if name in self.reserved: raise ToolError("%s is a built-in tool: pick another name" % name)
        description = " ".join(str(description or "").split())[:200]
        if len(description) < 12: raise ToolError("the description must say in a sentence what the tool does and when to use it")
        script = str(script or "").replace("\r\n", "\n").strip()
        if not script: raise ToolError("the script is empty")
        if len(script) > self.script_max: raise ToolError("the script is over %d characters: keep only what matters" % self.script_max)
        if re.search(r"(^|[\s;&|(])sudo\b", script): raise ToolError("no sudo in a built tool")
        args = parse_args(args)
        bad = self.check(script)
        if bad: raise ToolError("bash cannot parse the script: %s" % bad)
        with self.lock:
            old = self.tools.get(name)
            if not old and len(self.tools) >= self.max:
                raise ToolError("there are already %d built tools: forget_tool one that is not used first" % self.max)
            t = {"name": name, "description": description, "args": args, "script": script, "by": by, "task": task,
                 "made": (old or {}).get("made") or time.time(), "changed": time.time(), "uses": (old or {}).get("uses", 0), "failed": 0}
            self.tools[name] = t; self._save(t)
        return {"ok": True, "name": name, "replaced": bool(old), "note": "%s is now a tool: call it by name" % name}

    def forget(self, name):
        name = str(name or "").strip()
        with self.lock:
            if name not in self.tools: raise ToolError("no built tool called %s" % name)
            del self.tools[name]
            try: os.remove(self._file(name))
            except OSError: pass
        return {"ok": True, "forgot": name}

    # ---- running one
    def run(self, name, args=None):
        with self.lock: t = self.tools.get(name)
        if not t: return {"ok": False, "error": "no such tool: %s" % name}
        env = dict(os.environ)
        for k in t.get("args") or {}: env[k] = str((args or {}).get(k, ""))
        try:
            p = subprocess.run(["bash", "-lc", t["script"]], capture_output=True, text=True, timeout=self.timeout, env=env, cwd=os.path.expanduser("~"))
            out = (p.stdout or "") + (("\n[stderr]\n" + p.stderr) if p.stderr else "")
            res = {"ok": p.returncode == 0, "exit": p.returncode, "output": out[-6000:]}
        except subprocess.TimeoutExpired: res = {"ok": False, "error": "still running after %d s; stopped" % self.timeout}
        except OSError as e: res = {"ok": False, "error": str(e)[:200]}
        with self.lock:
            if name in self.tools:
                t["uses"] = int(t.get("uses") or 0) + 1; t["failed"] = 0 if res["ok"] else int(t.get("failed") or 0) + 1; t["last"] = time.time()
                try: self._save(t)
                except OSError: pass
        return res

    # ---- the toolsmith: a second pass of the model, after a task that took several commands
    def brief(self, machine, request, commands, existing):
        """the messages for that pass"""
        lines = "\n".join("%d. %s" % (i + 1, c[:600]) for i, c in enumerate(commands[-12:]))
        user = "The owner asked: %s\n\nThese commands worked, in order:\n%s\n\nTools that already exist: %s\n\nReply with only the JSON object." % (
            str(request)[:600], lines, ", ".join(sorted(existing)) or "none")
        return [{"role": "system", "content": SMITH % (machine or "a small Linux computer")}, {"role": "user", "content": user}]

    def keep(self, reply, task=None):
        """store what the toolsmith wrote. -> the tool's name, or None when it skipped or what it wrote will not do"""
        j = reply_json(reply)
        if not j or j.get("skip") or not j.get("name"): return None
        if self.has(str(j["name"]).strip().lower()): return None               # it may improve on a tool, never quietly replace one
        try: return self.make(j.get("name"), j.get("description"), j.get("script"), j.get("args"), by="toolsmith", task=task)["name"]
        except ToolError: return None
