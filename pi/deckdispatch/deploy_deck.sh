#!/usr/bin/env bash
# Switch on, on the Pi: route choice + covert mode, the deck's own dispatcher, its bridge to the dash display.
# Run detached (the Tailscale link drops):  setsid nohup bash ~/deploy_deck.sh > ~/deploy_deck.log 2>&1 &
# Every patched file was backed up by its installer; if the deck app does not come back, this puts the old files back.
set -u
export XDG_RUNTIME_DIR=/run/user/$(id -u)
say() { echo "$(date +%H:%M:%S)  $*"; }
app_up() { curl -s -m 3 http://127.0.0.1:8130/gev/settings 2>/dev/null | grep -q '"settings"'; }
wait_app() { for i in $(seq 1 "$1"); do app_up && return 0; sleep 2; done; return 1; }
agent_pids() { ps -eo pid=,args= | awk '$2 ~ /python3$/ && $3 == "deck_agent.py" {print $1}'; }

rollback() {
  say "ROLLBACK: putting the old files back"
  [ -f ~/cyberdeck/nav.py.bak-routing-1128 ] && cp -p ~/cyberdeck/nav.py.bak-routing-1128 ~/cyberdeck/nav.py
  [ -f ~/cyberdeck/front.html.bak-routing-1128 ] && cp -p ~/cyberdeck/front.html.bak-routing-1128 ~/cyberdeck/front.html
  [ -f ~/cyberdeck/cyberdeck.py.bak-dispatch-1128 ] && cp -p ~/cyberdeck/cyberdeck.py.bak-dispatch-1128 ~/cyberdeck/cyberdeck.py
  [ -f ~/bimo/deck_agent.py.bak-routing-1128 ] && cp -p ~/bimo/deck_agent.py.bak-routing-1128 ~/bimo/deck_agent.py
  systemctl --user restart cyberdeck
  wait_app 45 && say "the deck app is back on the old files" || say "the deck app is STILL not answering"
}

say "STEP 0 before: $(curl -s -m 3 http://127.0.0.1:8130/gev/pos | python3 -c 'import sys,json; d=json.load(sys.stdin); print("%s mph, nav active %s" % (round(d.get("mph") or 0), d.get("nav_active")))' 2>/dev/null)"
app_up || { say "the deck app is not answering before any change: stopping here"; say "DEPLOY FAILED"; exit 1; }

say "STEP 1 route choice + covert mode"
( cd ~/cyberdeck && python3 routing_install.py ) || { say "routing_install refused: nothing was changed"; say "DEPLOY FAILED"; exit 1; }
say "STEP 2 dispatcher: radio send, dictation, display bridge, service"
( cd ~/deckdispatch && python3 deckdispatch_install.py ) || { say "deckdispatch_install refused"; rollback; say "DEPLOY FAILED"; exit 1; }

say "STEP 3 the patched files compile"
python3 -m py_compile ~/cyberdeck/nav.py ~/cyberdeck/routing.py ~/cyberdeck/cyberdeck.py ~/bimo/deck_agent.py ~/deckdispatch/deckdispatch.py || { rollback; say "DEPLOY FAILED"; exit 1; }

say "STEP 4 restart the deck app"
systemctl --user restart cyberdeck
if ! wait_app 45; then
  say "the deck app did not come back in 90 s"; journalctl --user -u cyberdeck -n 25 --no-pager | cut -c1-220
  rollback; say "DEPLOY FAILED"; exit 1
fi
say "the deck app answers again"

say "STEP 5 start the dispatcher"
systemctl --user daemon-reload
systemctl --user enable --now deckdispatch 2>&1 | tail -1
sleep 3
systemctl --user is-active deckdispatch

say "STEP 6 restart the display agent"
for p in $(agent_pids); do kill "$p"; done
sleep 2
for p in $(agent_pids); do kill -9 "$p"; done
( cd ~/bimo && setsid nohup python3 deck_agent.py >> deck_agent.log 2>&1 & )
sleep 6
say "display agent pid(s): $(agent_pids | tr '\n' ' ')"

say "STEP 7 checks"
curl -s -m 4 http://127.0.0.1:8130/gev/settings | python3 -c 'import sys,json; s=json.load(sys.stdin)["settings"]; print("  nav settings: covert=%s route_pref=%s" % (s.get("covert"), s.get("route_pref")))'
curl -s -m 4 http://127.0.0.1:8130/nav | python3 -c 'import sys,json; d=json.load(sys.stdin); print("  nav state: covert=%s route_pref=%s status=%s" % (d.get("covert"), d.get("route_pref"), d.get("status")))'
echo "  radio endpoint: $(curl -s -m 6 -X POST -H 'Content-Type: application/json' -d '{"text":""}' http://127.0.0.1:8130/radio/send | cut -c1-120)"
curl -s -m 4 http://127.0.0.1:8145/api/state | python3 -c 'import sys,json; d=json.load(sys.stdin)["dispatch"]; print("  dispatcher: home=%s auto=%s tasks=%s offloaded=%s" % (d.get("home"), d.get("auto"), d.get("total"), d.get("offloaded")))'
ss -ltn | grep ":8145 " | awk '{print "  dispatcher listens on", $4}'
tail -n 4 ~/bimo/deck_agent.log | cut -c1-160 | sed 's/^/  agent log: /'
say "after: $(curl -s -m 3 http://127.0.0.1:8130/gev/pos | python3 -c 'import sys,json; d=json.load(sys.stdin); print("fix %s, %s mph" % (d.get("fix"), round(d.get("mph") or 0)))' 2>/dev/null)"
say "DEPLOY DONE"
