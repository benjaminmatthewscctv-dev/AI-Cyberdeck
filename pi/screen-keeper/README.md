# 7" touchscreen upkeep (deckhub)

- `keeper.py` + `screen-keeper.service`: brings the screen back after a 5 V dip resets its controller
  (panel power 0x85 and backlight 0x86 on I2C 11-0045 drop to 0). Install to `/opt/screen-keeper/`,
  unit to `/etc/systemd/system/`, then `sudo systemctl enable --now screen-keeper`.
- Orientation (set 2026-09-23): the panel scan lines are held at 0x08 by screen-keeper, the DSI output runs at
  `transform normal` (`kanshi-config`, installed as `~/.config/kanshi/config`), and `99-dsi-touch-rotate.rules` flips
  touch on both axes. Copy to `/etc/udev/rules.d/`, then
  `sudo udevadm control --reload`. It applies whenever the touch device appears, including after
  screen-keeper re-attaches it.
