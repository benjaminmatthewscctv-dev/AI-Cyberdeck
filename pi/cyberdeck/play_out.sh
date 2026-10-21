#!/bin/sh
# play_out.sh <wav> - the deck's voice on this Pi's own speaker (Codec Zero) and on the BIMO display /
# car stereo through the bimo_display sink (display_audio.py streams its monitor to the display).
aplay -q "$1" &
paplay -d bimo_display "$1" 2>/dev/null
wait
