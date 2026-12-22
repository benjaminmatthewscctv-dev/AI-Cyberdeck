#!/bin/sh
# the dispatcher's page in a window of its own
url=http://127.0.0.1:8145/
if [ -x /snap/bin/chromium ]; then exec /snap/bin/chromium --app="$url"; fi
exec xdg-open "$url"
