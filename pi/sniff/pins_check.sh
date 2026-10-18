#!/usr/bin/env bash
export PATH=$HOME/.local/bin:$PATH
LOG=~/pins_check.log; DONE=~/pins_check.done; rm -f $DONE; exec >$LOG 2>&1
date
for p in /proc/[0-9]*; do ls -l $p/fd 2>/dev/null | grep -q ttyACM && echo "HOLDER: $(tr "\0" " " < $p/cmdline)"; done
deckctl flash giga giga_deck_pro; echo "flash rc=$?"
sleep 8
P=$(arduino-cli board list | awk "/Giga/ && /serial/ {print \$1; exit}"); echo "port $P"
stty -F "$P" 115200 raw -echo
exec 3<>"$P"; sleep 1
printf "PINS\n" >&3
timeout 14 cat <&3 | tr -d "\r" | grep -a "^PID"
exec 3>&-
date; touch $DONE
