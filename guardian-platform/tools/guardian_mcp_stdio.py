#!/usr/bin/env python3
"""Guardian MCP stdio shim: lets a desktop AI host that only runs local (stdio) MCP servers talk to Guardian.

It reads newline-delimited JSON-RPC messages on stdin, POSTs each one to Guardian's Streamable HTTP endpoint
(`<GUARDIAN_URL>/mcp`) with the agent's bearer token, and writes every JSON-RPC reply to stdout, one per line.
Nothing but JSON-RPC ever goes to stdout; diagnostics go to stderr. Standard library only.

    GUARDIAN_URL          https://<your-guardian>         (".../mcp" is added when missing)
    GUARDIAN_AGENT_TOKEN  gag_...                         (Money -> Agents -> Connect an assistant; shown once)
    GUARDIAN_CA_FILE      optional CA bundle for a private TLS certificate
    GUARDIAN_TIMEOUT      optional, seconds per request (default 30)

Host config (Claude Desktop style):
    {"mcpServers": {"guardian": {"command": "python", "args": ["<path-to>/guardian-platform/tools/guardian_mcp_stdio.py"],
                                 "env": {"GUARDIAN_URL": "https://<your-guardian>", "GUARDIAN_AGENT_TOKEN": "gag_..."}}}}
"""
from __future__ import annotations

import json
import os
import ssl
import sys
import urllib.error
import urllib.request


def endpoint(base: str) -> str:
    base = (base or "").strip().rstrip("/")
    return base if base.endswith("/mcp") else base + "/mcp"


def log(msg: str) -> None:
    print(f"guardian-mcp: {msg}", file=sys.stderr, flush=True)


def _error(id_, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def _sse_messages(text: str) -> list[dict]:
    """JSON-RPC messages from a text/event-stream body (data: lines, events split by a blank line)."""
    out, data = [], []
    for line in text.splitlines() + [""]:
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
        elif not line.strip() and data:
            try:
                out.append(json.loads("\n".join(data)))
            except ValueError:
                log("ignored a malformed event")
            data = []
    return out


class Shim:
    def __init__(self, url: str, token: str, timeout: float = 30.0, cafile: str | None = None):
        self.url, self.token, self.timeout = endpoint(url), token, timeout
        self.ctx = ssl.create_default_context(cafile=cafile) if cafile else None
        self.protocol: str | None = None
        self.session: str | None = None

    def forward(self, line: str) -> list[dict]:
        """One stdin line -> the JSON-RPC messages to write back (empty for notifications)."""
        try:
            msg = json.loads(line)
        except ValueError:
            return [_error(None, -32700, "Parse error")]
        ids = [m.get("id") for m in (msg if isinstance(msg, list) else [msg]) if isinstance(m, dict) and "id" in m]
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "Authorization": f"Bearer {self.token}"}
        if self.protocol:
            headers["MCP-Protocol-Version"] = self.protocol
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        req = urllib.request.Request(self.url, data=line.encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ctx) as resp:
                status, ctype = resp.status, resp.headers.get("Content-Type", "")
                self.session = resp.headers.get("Mcp-Session-Id") or self.session
                body = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            status, ctype = exc.code, exc.headers.get("Content-Type", "") if exc.headers else ""
            body = exc.read().decode("utf-8", "replace") if exc.fp else ""
        except (urllib.error.URLError, OSError) as exc:
            log(f"cannot reach Guardian: {exc}")
            return [_error(i, -32603, "Guardian cannot be reached right now. Check GUARDIAN_URL and the network.") for i in ids]
        if status == 202 or not body.strip():
            if status >= 400:
                return [_error(i, -32603, f"Guardian answered HTTP {status}") for i in ids]
            return []
        msgs = _sse_messages(body) if "text/event-stream" in ctype else None
        if msgs is None:
            try:
                parsed = json.loads(body)
            except ValueError:
                return [_error(i, -32603, f"Guardian answered HTTP {status} with something that is not JSON") for i in ids]
            msgs = parsed if isinstance(parsed, list) else [parsed]
        out = []
        for m in msgs:
            if not isinstance(m, dict):
                continue
            if m.get("error") is not None and m.get("id") is None and len(ids) == 1:
                m = {**m, "id": ids[0]}                  # an HTTP-level refusal (401, 400): give it the request's id
            if isinstance(m.get("result"), dict) and m["result"].get("protocolVersion"):
                self.protocol = str(m["result"]["protocolVersion"])
            out.append(m)
        return out


def main() -> int:
    url, token = os.environ.get("GUARDIAN_URL", ""), os.environ.get("GUARDIAN_AGENT_TOKEN", "")
    if not url or not token:
        log("set GUARDIAN_URL and GUARDIAN_AGENT_TOKEN (the gag_ token from Guardian -> Money -> Agents)")
        return 2
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8", newline="\n")    # MCP stdio is UTF-8; Windows defaults differ
        except (AttributeError, ValueError):
            pass
    shim = Shim(url, token, float(os.environ.get("GUARDIAN_TIMEOUT", "30")), os.environ.get("GUARDIAN_CA_FILE") or None)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        for m in shim.forward(line):
            sys.stdout.write(json.dumps(m, separators=(",", ":")) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
