#!/usr/bin/env bash
# Open the cyberdeck (the desktop / menu shortcut runs this): start the app and the globe if they are down, then (re)open the window.
# The window is a user unit (cyberdeck-front: chromium --app on :8130); restarting it is how a closed window comes back.
systemctl --user is-active --quiet cyberdeck || systemctl --user start cyberdeck
systemctl --user is-active --quiet godseye || systemctl --user start godseye 2>/dev/null || true
systemctl --user restart cyberdeck-front
