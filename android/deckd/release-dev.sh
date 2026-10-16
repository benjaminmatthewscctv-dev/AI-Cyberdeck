#!/usr/bin/env bash
# Publishes a DeckD DEV build to the deck, where the dev app finds it (Updater: the cyberdeck app's :8130/update/ at any address
# the deck answers on, and deckhub's update server as gaugelink-dev). Dev builds are signed with this PC's debug key, so they
# update over each other; a release APK never installs over the dev app and the other way round.
#
#   bash release-dev.sh "what changed"
#
# 1. bump versionCode (and versionName) in app/build.gradle.kts - the app only offers a build with a higher versionCode
# 2. run this: it builds the debug APK offline, hashes it, writes version.json and copies both to the Pi (~/www/gaugelink-dev)
set -euo pipefail
cd "$(dirname "$0")"
NOTES="${1:-}"
HOST="${DECKHUB_SSH:-techup-dev0@100.100.233.56}"
KEY="${DECKHUB_KEY:-$HOME/.ssh/id_ed25519_bimo}"
export JAVA_HOME="${JAVA_HOME:-/c/Program Files/Android/Android Studio/jbr}"

./gradlew.bat --offline assembleDebug -q
APK=app/build/outputs/apk/debug/app-debug.apk
CODE=$(sed -n 's/^\s*versionCode = \([0-9]*\).*/\1/p' app/build.gradle.kts | head -1)
NAME=$(sed -n 's/^\s*versionName = "\([^"]*\)".*/\1/p' app/build.gradle.kts | head -1)-dev
FILE="DeckD-dev-$NAME.apk"
mkdir -p release/dev
cp "$APK" "release/dev/$FILE"; cp "$APK" "release/dev/DeckD-dev.apk"
SHA=$(sha256sum "release/dev/$FILE" | cut -d' ' -f1)
/c/Python314/python - "$CODE" "$NAME" "$FILE" "$SHA" "$NOTES" > release/dev/version.json <<'PY'
import json, sys
code, name, apk, sha, notes = sys.argv[1:6]
print(json.dumps({"versionCode": int(code), "versionName": name, "apk": apk, "sha256": sha, "notes": notes}, indent=1))
PY
ssh -i "$KEY" -o BatchMode=yes "$HOST" 'mkdir -p ~/www/gaugelink-dev'
scp -q -i "$KEY" -o BatchMode=yes "release/dev/$FILE" release/dev/DeckD-dev.apk release/dev/version.json "$HOST":www/gaugelink-dev/
echo "published $FILE (versionCode $CODE) to $HOST:~/www/gaugelink-dev - the dev app offers it on its next check"
