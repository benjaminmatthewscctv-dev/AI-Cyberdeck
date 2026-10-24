# displaylink - the UNO Q as the display's private 5 GHz WiFi

The phone hotspot is 2.4 GHz and relays every packet between the Pi and the display (300-1900 ms round trips measured).
With this, the UNO Q's WiFi becomes an access point only the display joins, and the Pi reaches it over the USB cable:

```
Pi ==USB (NCM, 192.168.77.1 <-> .2)== UNO Q ))) 5 GHz BIMO-NAV 10.88.0.1 ((( display 10.88.0.10
Pi ))) phone hotspot (internet, phone second screen source, GIGA)
```

| Piece | What |
|---|---|
| `root-setup.sh` (sudo, once) | WiFi country US (5 GHz AP needs it), USB network function on the adb gadget, DHCP (`dnsmasq.conf`), beacon relay, alvik-hub off |
| `displaylink.sh on/off/status` (arduino) | raise or drop BIMO-NAV; `on` pauses `deck-wifi-prefer` |
| `beacon_relay.py` | re-broadcasts the display's UDP 5832 beacon on the USB link; the beacon holds the display's own IP so Pi services connect straight to it |
| `root-undo.sh` (sudo) | removes everything root-setup.sh added |

The Pi needs no changes: NetworkManager takes a DHCP lease on the new USB interface (pinned to 192.168.77.1, no default route,
a classless route to 10.88.0.0/24). While BIMO-NAV is up the UNO Q has no internet of its own (no Tailscale); the Pi reaches it
over the cable, and the Pi's deck relay already pipes the GIGA to deckd over USB.

Moving the display: `python3 ~/bimo/bimohub.py --host <display> --wifi BIMO-NAV <psk>` on the Pi (psk in `~/.config/displaylink/psk` on the UNO Q).
Back: the same with the hotspot's SSID and passphrase. If BIMO-NAV vanishes the display runs its own AP after 60 s.
