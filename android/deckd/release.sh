#!/usr/bin/env bash
# Publishes a DeckD release to deckhub, where the app finds it on its next update check (and its 6-hourly background check
# posts a notification). The channel stays ~/www/gaugelink: DeckD keeps Gauge Link's application id, so the Gauge Link builds
# still on phones (1.3 and older) look there too and update themselves into DeckD.
#
#   bash release.sh "what changed"
#
# 1. bump versionCode (and versionName) in app/build.gradle.kts - the app only offers a release with a higher versionCode
# 2. run this: it builds the signed release APK, hashes it, writes version.json and copies both to deckhub
#
# Signing uses the key named in keystore.properties. Every release must use that same key, or Android refuses to update over it.
set -euo pipefail
cd "$(dirname "$0")"

NOTES="${1:-}"
HOST="${DECKHUB_SSH:-techup-dev0@192.168.1.238}"           # the Pi on the LAN; the phone itself reaches it over Tailscale
export JAVA_HOME="${JAVA_HOME:-/c/Program Files/Android/Android Studio/jbr}"

[ -f keystore.properties ] || { echo "keystore.properties missing - releases must be signed with the Gauge Link/DeckD key"; exit 1; }

./gradlew assembleRelease --no-daemon -q
APK=app/build/outputs/apk/release/app-release.apk
AAPT=$(ls -d "${LOCALAPPDATA:-$HOME/AppData/Local}/Android/Sdk/build-tools/"* | sort -V | tail -1)/aapt2.exe
BADGE=$("$AAPT" dump badging "$APK" | head -1)
CODE=$(echo "$BADGE" | sed -n "s/.*versionCode='\([0-9]*\)'.*/\1/p")
NAME=$(echo "$BADGE" | sed -n "s/.*versionName='\([^']*\)'.*/\1/p")
FILE="DeckD-$NAME.apk"

mkdir -p release
cp "$APK" "release/$FILE"
cp "$APK" "release/DeckD.apk"                              # a stable name for installing by hand from the phone's browser
SHA=$(sha256sum "release/$FILE" | cut -d' ' -f1)
python - "$CODE" "$NAME" "$FILE" "$SHA" "$NOTES" > release/version.json <<'PY'
import json, sys
code, name, apk, sha, notes = sys.argv[1:6]
print(json.dumps({"versionCode": int(code), "versionName": name, "apk": apk, "sha256": sha, "notes": notes}, indent=1))
PY

ssh -o BatchMode=yes "$HOST" 'mkdir -p ~/www/gaugelink'
scp -q -o BatchMode=yes "release/$FILE" "release/DeckD.apk" release/version.json "$HOST":www/gaugelink/
echo "published DeckD $NAME (build $CODE) to deckhub"
cat release/version.json
