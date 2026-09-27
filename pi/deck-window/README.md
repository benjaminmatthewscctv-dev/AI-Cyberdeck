# deck-window: the dashboard and admin panel as windows on deckhub's desktop

Two ordinary labwc windows on the Pi 5's 7" screen. You can move, resize, minimize, maximize and close them like any other window.

- **Deck Dashboard** (`deck_window.py`, GTK 3). This is the page the gauge shows (`../gauge-display/deck_panel.py`): system, GPS, CSI,
  both cameras, room label and vitals, redrawn twice a second. It scales with the window and keeps its 5:3 shape.
  - **Gauge** button (or G): puts it full-screen on the DiaGauge. gauge-display mirrors the virtual output GAUGE-1 to the gauge; in
    `tiles` mode the gauge switches to the window by itself and goes back to its tiles when the window leaves.
  - To bring it back, press Gauge again or Esc. Or launch Deck Dashboard again from the taskbar or menu: the app runs only once, and a
    second launch returns the window to the 7" screen.
  - **Admin** button (or A): opens the admin panel.
  - F11: full screen on the 7" screen.
- **Deck Admin** (`deck_window.py admin` → `admin.html` in a Chromium app window with its own profile, `~/.config/deck-admin-chromium`).
  The deck's web panels as tabs, each with a live/down light:
  - DeckD on the UNO Q (`100.124.191.33:8080`);
  - the CSI dashboard (`:8000`);
  - the SkyViper camera (`:8001`);
  - the AI router's `/health`, which shows whether the home PC is reachable.

  "open alone" opens a panel in a window of its own. DeckD asks for its API token in its own field; that token is never stored here.

Addresses are Tailscale IPs rather than names. deckhub runs with Tailscale DNS off, and neither `laptop-r4uvue36` nor `Pansie.local`
resolves on every network the deck joins (found on 2026-09-27).

## Install (as the desktop user, techup-dev0)

```
mkdir -p ~/deck-window && cp deck_window.py admin.html *.desktop ~/deck-window/
cp deck-dashboard.desktop deck-admin.desktop ~/.local/share/applications/     # the menu (System Tools)
cp deck-dashboard.desktop ~/.config/autostart/                                # the dashboard opens at login (optional)
```

Taskbar buttons: in `~/.config/wf-panel-pi/wf-panel-pi.ini`, `[panel]`, set
`launchers=x-www-browser pcmanfm x-terminal-emulator deck-dashboard deck-admin`.

Don't put the launchers in `~/Desktop`. pcmanfm draws the desktop icons on GAUGE-1, where they would show up on the gauge.

Needs `python3-gi`, `python3-pil`, `chromium` and `wlr-randr`; all of these ship with Raspberry Pi OS desktop.
