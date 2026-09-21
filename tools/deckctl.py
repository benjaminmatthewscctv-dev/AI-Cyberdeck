#!/usr/bin/env python3
"""Command-line control of deckd (works on the UNO Q itself or from any PC on the network).

  deckctl.py state                      live state as JSON          deckctl.py ask "question"      ask the assistant
  deckctl.py page dashboard|chat|sensors|gps|system|next            deckctl.py profile chat|coder|vision
  deckctl.py theme midnight|amber|paper|next                        deckctl.py say "text"          speak through TTS
  deckctl.py type "text"                typed on the UNO Q          deckctl.py action <any action string from config.yaml>
  deckctl.py reload                     re-read config.yaml         deckctl.py frame out.jpg       save the current screen
Options: --host <ip[:port]> (env DECK_HOST, default 127.0.0.1:8080)   --token <api.token> (env DECK_TOKEN)"""
import os, sys, json, urllib.request, urllib.error

argv = sys.argv[1:]; opts = {}; args = []
i = 0
while i < len(argv):
    if argv[i].startswith("--") and i + 1 < len(argv): opts[argv[i][2:]] = argv[i + 1]; i += 2
    else: args.append(argv[i]); i += 1
HOST = opts.get("host") or os.environ.get("DECK_HOST") or "127.0.0.1"
if ":" not in HOST: HOST += ":8080"
TOKEN = opts.get("token") or os.environ.get("DECK_TOKEN") or ""


def call(method, path, body=None):
    req = urllib.request.Request("http://%s%s" % (HOST, path), data=json.dumps(body).encode() if body is not None else None, method=method, headers={"X-Deck-Token": TOKEN})
    try:
        with urllib.request.urlopen(req, timeout=30) as r: return r.read()
    except urllib.error.HTTPError as e: return e.read()


if not args: sys.exit(__doc__)
cmd, rest = args[0], " ".join(args[1:])
if cmd == "state": print(json.dumps(json.loads(call("GET", "/state")), indent=1))
elif cmd == "frame": open(rest or "frame.jpg", "wb").write(call("GET", "/frame.jpg"))
elif cmd in ("ask", "say", "type"): print(call("POST", "/" + cmd, {"text": rest}).decode())
elif cmd in ("page", "profile", "theme"): print(call("POST", "/action", {"action": cmd + ":" + rest}).decode())
elif cmd == "action": print(call("POST", "/action", {"action": rest}).decode())
elif cmd == "reload": print(call("POST", "/reload", {}).decode())
else: sys.exit(__doc__)
