#!/usr/bin/env bash
# The deck's voice on the Pi 5: Raspberry Pi Codec Zero (DA7213) for the external speaker and the microphone.
#
# The board is detected on its own - its HAT EEPROM loads the overlay, so it appears as card 2 without any dtoverlay line. What it does
# NOT do is come up routed: the DA7213 boots with its output mixers disconnected and Lineout muted, so a speaker plugged in is silent
# even though everything looks present. Raspberry Pi publish tested mixer presets for exactly this, and this script applies one,
# saves it so it survives a reboot, and makes the codec the default ALSA device instead of HDMI.
#
#   bash setup-audio.sh              speaker out + onboard microphone (the default)
#   bash setup-audio.sh headphone    headphone out + stereo microphone input
set -euo pipefail

CARD="${DECK_AUDIO_CARD:-}"
if [ -z "$CARD" ]; then
  CARD=$(awk '/RPi_Codec_Zero|Codec Zero/ {gsub(/[^0-9]/,"",$1); print $1; exit}' /proc/asound/cards || true)
fi
[ -n "$CARD" ] || { echo "No Codec Zero found in /proc/asound/cards - check the HAT is seated."; exit 1; }
echo "Codec Zero is card $CARD"

case "${1:-speaker}" in
  headphone) STATE=Codec_Zero_StereoMIC_record_and_HP_playback.state ;;
  playback)  STATE=Codec_Zero_Playback_only.state ;;
  *)         STATE=Codec_Zero_OnboardMIC_record_and_SPK_playback.state ;;
esac

mkdir -p ~/codec
[ -f ~/codec/"$STATE" ] || curl -fsSL -o ~/codec/"$STATE" "https://raw.githubusercontent.com/raspberrypi/Pi-Codec/master/$STATE"
sudo alsactl restore -f ~/codec/"$STATE" "$CARD" 2>/dev/null || true   # "use case configuration" warnings here are harmless
sudo alsactl store "$CARD"                                            # alsa-restore.service replays this at every boot

sudo tee /etc/asound.conf >/dev/null <<EOF
# The deck speaks and listens through the Codec Zero, not HDMI.
pcm.!default {
  type asym
  playback.pcm { type plug slave.pcm "hw:$CARD,0" }
  capture.pcm  { type plug slave.pcm "hw:$CARD,0" }
}
ctl.!default { type hw card $CARD }
EOF

echo "applied $STATE"
amixer -c "$CARD" sget Lineout   2>/dev/null | tail -1 | sed 's/^ */  Lineout:   /'
amixer -c "$CARD" sget Headphone 2>/dev/null | tail -1 | sed 's/^ */  Headphone: /'
echo
echo "test playback:  speaker-test -c 2 -t sine -f 440 -l 1"
echo "test capture :  arecord -d 3 -f S16_LE -r 16000 -c 1 /tmp/mic.wav && aplay /tmp/mic.wav"
echo "louder/quieter: amixer -c $CARD sset Lineout 80%   (then: sudo alsactl store $CARD)"
