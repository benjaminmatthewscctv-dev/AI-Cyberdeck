"""The stdio shim (tools/guardian_mcp_stdio.py) against a mock Streamable HTTP server on 127.0.0.1."""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SHIM = Path(__file__).resolve().parents[2] / "tools" / "guardian_mcp_stdio.py"
TOKEN = "gag_test_token"


class Mock(BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *a):  # quiet
        pass

    def _send(self, code, body=b"", ctype="application/json"):
        self.send_response(code)
        if body:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        Mock.seen.append({"path": self.path, "auth": self.headers.get("Authorization"),
                          "accept": self.headers.get("Accept"), "pv": self.headers.get("MCP-Protocol-Version"), "body": raw})
        if self.path != "/mcp":
            return self._send(404, b'{"detail":"Not Found"}')
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self._send(401, json.dumps({"jsonrpc": "2.0", "id": None,
                                               "error": {"code": -32001, "message": "bad token"}}).encode())
        msg = json.loads(raw)
        if isinstance(msg, list):
            return self._send(400, json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Batches"}}).encode())
        if "id" not in msg:
            return self._send(202)
        if msg["method"] == "initialize":
            res = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "guardian"}}
            return self._send(200, json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": res}).encode())
        if msg["method"] == "stream":
            ev = json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"streamed": "é"}})
            return self._send(200, f"event: message\ndata: {ev}\n\n".encode(), "text/event-stream")
        return self._send(200, json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"echo": msg["method"]}}).encode())


def run_shim(lines, url, token=TOKEN):
    env = {**os.environ, "GUARDIAN_URL": url, "GUARDIAN_AGENT_TOKEN": token, "PYTHONIOENCODING": "utf-8"}
    p = subprocess.run([sys.executable, str(SHIM)], input="\n".join(lines) + "\n", capture_output=True, text=True,
                       encoding="utf-8", env=env, timeout=30)
    return p, [json.loads(x) for x in p.stdout.splitlines() if x.strip()]


def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def test_shim_forwards_and_tracks_protocol():
    Mock.seen = []
    srv, url = server()
    try:
        msgs = [json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "stream"}),
                "{broken",
                json.dumps([{"jsonrpc": "2.0", "id": 9, "method": "ping"}])]
        p, out = run_shim(msgs, url)
        assert p.returncode == 0, p.stderr
        assert [m.get("id") for m in out] == [1, 2, 3, None, 9]           # the notification produced nothing
        assert out[0]["result"]["protocolVersion"] == "2025-06-18"
        assert out[1]["result"] == {"echo": "tools/list"}
        assert out[2]["result"] == {"streamed": "é"}                     # text/event-stream reply, UTF-8 intact
        assert out[3]["error"]["code"] == -32700
        assert out[4]["error"]["code"] == -32600                          # the server's batch refusal, given the id
        assert all(s["path"] == "/mcp" and s["auth"] == f"Bearer {TOKEN}" for s in Mock.seen)
        assert "text/event-stream" in Mock.seen[0]["accept"] and "application/json" in Mock.seen[0]["accept"]
        assert Mock.seen[0]["pv"] is None and Mock.seen[1]["pv"] == "2025-06-18"   # header after the handshake
        assert len(Mock.seen) == 5                                         # the broken line never left the machine
    finally:
        srv.shutdown()


def test_shim_bad_token_and_unreachable_and_missing_env():
    srv, url = server()
    try:
        p, out = run_shim([json.dumps({"jsonrpc": "2.0", "id": 5, "method": "ping"})], url + "/mcp", token="gag_wrong")
        assert out == [{"jsonrpc": "2.0", "id": 5, "error": {"code": -32001, "message": "bad token"}}]
    finally:
        srv.shutdown()
    p, out = run_shim([json.dumps({"jsonrpc": "2.0", "id": 6, "method": "ping"})], "http://127.0.0.1:1")
    assert out[0]["id"] == 6 and out[0]["error"]["code"] == -32603 and "cannot be reached" in out[0]["error"]["message"]
    assert "cannot reach" in p.stderr
    env = {k: v for k, v in os.environ.items() if k not in ("GUARDIAN_URL", "GUARDIAN_AGENT_TOKEN")}
    q = subprocess.run([sys.executable, str(SHIM)], input="", capture_output=True, text=True, env=env, timeout=30)
    assert q.returncode == 2 and "GUARDIAN_AGENT_TOKEN" in q.stderr and q.stdout == ""


def test_shim_endpoint_helper():
    sys.path.insert(0, str(SHIM.parent))
    try:
        import guardian_mcp_stdio as shim
    finally:
        sys.path.pop(0)
    assert shim.endpoint("https://g.example/") == "https://g.example/mcp"
    assert shim.endpoint("https://g.example/mcp") == "https://g.example/mcp"
    assert shim._sse_messages('data: {"a":1}\n\ndata: {"b":\ndata: 2}\n\n') == [{"a": 1}, {"b": 2}]
