# gauge-display (deckhub)

The DiaGauge as the Pi's second screen, which the Gauge Link app can take over.

- **Desktop:** labwc creates a virtual output `GAUGE-1` (800x480) to the right of the 7" screen. The service captures it
  (grim, raw), encodes baseline 4:2:0 JPEG and sends it to the gauge over USB: one frame in flight, at most 8 fps, only when
  the picture changed (plus a keepalive every 5 s). Measured on deckhub: capture 12 ms, encode 5 ms, send+show 51 ms.
- **Takeover (TCP 47830):** `HELLO,<deck token>` then `F<len>` + JPEG frames (`.` = shown), `C<cmd>` for a console command,
  `R` or closing the connection to release. Tested from a PC over WiFi: 60 frames in 5 s (12 fps), none refused.

Install (as the desktop user):
1. Merge `labwc-keybinds.xml` into `~/.config/labwc/rc.xml` (inside `<openbox_config>`), then `kill -HUP $(pidof labwc)`.
   Needs `wtype`, `grim`, `wlr-randr`, `python3-pil`, `python3-serial`.
2. Deck token (never in git): write it to `~/.config/gauge-display/token`, `chmod 600`.
3. `gauge_display.py` to `~/gauge-display/`, the unit to `~/.config/systemd/user/`, then
   `systemctl --user enable --now gauge-display`. State: `$XDG_RUNTIME_DIR/gauge-display.json`.
