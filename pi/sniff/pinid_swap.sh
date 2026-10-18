#!/usr/bin/env bash
# Back up cyberbuff from the GIGA, then flash giga_deck_pro (PIN ID). Aborts before flashing if the backup is bad.
export PATH=$HOME/.local/bin:$PATH
LOG=~/pinid_swap.log; DONE=~/pinid_swap.done; rm -f $DONE; exec >$LOG 2>&1
fin(){ echo "RESULT $1"; date; touch $DONE; exit 0; }
date
DFU=$(find ~/.arduino15 -name dfu-util -type f | head -1); echo "dfu-util: $DFU"
BK=~/giga_backup; mkdir -p $BK; TS=$(date +%Y%m%d_%H%M%S)
B=$(mktemp -d)
arduino-cli compile -b arduino:mbed_giga:giga --output-dir $B ~/deck/sketches/giga_deck_pro >/dev/null || fin "compile-failed (nothing stopped)"
ls -l $B/giga_deck_pro.ino.bin
echo "== stopping port holders"
systemctl --user stop cyberdeck.service; echo "cyberdeck: $(systemctl --user is-active cyberdeck.service)"
pkill -f mic_receiver.py; pkill -f roadscout_logger.py; sleep 2
for p in /proc/[0-9]*; do ls -l $p/fd 2>/dev/null | grep -q ttyACM0 && echo "STILL HOLDING: $(tr "\0" " " < $p/cmdline)"; done
PORT=$(arduino-cli board list | awk "/Giga/ && /serial/ {print \$1; exit}"); echo "run port: $PORT"
stty -F "$PORT" 1200; sleep 4
GP=$(arduino-cli board list | awk "/Giga/ && /dfu/ {print \$1; exit}"); echo "dfu path: $GP"
[ -n "$GP" ] || fin "no-dfu"
"$DFU" -l -p "$GP" 2>&1 | grep -i -E "alt|Found" 
echo "== backup 0x08040000 +0x1C0000"
F=$BK/cyberbuff_$TS.bin
"$DFU" -p "$GP" -a 0 -s 0x08040000:0x1C0000 -U "$F" 2>&1 | tail -4
SZ=$(stat -c %s "$F" 2>/dev/null || echo 0); echo "backup size $SZ"
python3 - "$F" <<PY
import sys,struct
d=open(sys.argv[1],"rb").read()
sp,rv=struct.unpack("<II",d[:8]) if len(d)>=8 else (0,0)
end=len(d.rstrip(b"\xff"))
print("sp=%08x reset=%08x used=%d" % (sp,rv,end))
ok = 0x20000000<=sp<=0x24080000 and 0x08040000<=rv<0x08200000 and end>20000
open(sys.argv[1]+".trim","wb").write(d[:(end+4095)//4096*4096])
print("VECTOR_OK" if ok else "VECTOR_BAD")
PY
if ! python3 -c "import sys" || ! grep -q VECTOR_OK $LOG; then
  "$DFU" -p "$GP" -a 0 -s 0x08040000:leave -U /dev/null >/dev/null 2>&1; "$DFU" -p "$GP" -e >/dev/null 2>&1
  fin "backup-bad (NOT flashed; GIGA left/needs replug; cyberdeck still stopped)"
fi
sha256sum "$F" "$F.trim" | tee $BK/cyberbuff_$TS.sha256
ln -sf "$F.trim" $BK/cyberbuff_latest.bin
echo "== flashing giga_deck_pro"
"$DFU" -p "$GP" -a 0 -s 0x08040000:leave -D $B/giga_deck_pro.ino.bin 2>&1 | tail -3
sleep 5; arduino-cli board list | grep -i giga
fin "ok backup=$F.trim"
