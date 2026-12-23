# The dispatcher on the VENTUNO Q

Page: http://127.0.0.1:8145/ on the board (Dispatcher icon on its desktop), or http://<board's address>:8145/ from another
device on the same network with the board's token (`~/.config/deckdispatch/token`). Tailscale is not needed.

**Selector.** *Main PC*: the PC's models answer (home network address, then `LAPTOP-R4UVUE36.local`, then Tailscale as a
spare). *Offline*: the board's own model on its NPU; nothing goes to the PC. Neither falls over to the other. The choice
survives a restart. Also "go offline" / "use the main PC" as a request, or `POST /api/dispatch/mode {"mode": "offline"}`.
Main PC mode unloads the board's model (about 7 GB). "Offline" does not cut the internet: web search still works if there is any.

**BiMo.** Offline uses port 9998, BiMo's brain port. When `~/bimo/node.sh up` runs, the dispatcher shares BiMo's 9B and never stops it.

**Screen brightness.** A slider at the top of the page, a slider in the desktop's system menu (top right corner), or "brightness 40",
"dim the screen", "brighter" as a request; from another device `POST /api/screen {"level": 20..100}`. The desktop darkens the picture
(GNOME extension `deck-brightness@deck`, loaded at the next login after it is installed); the backlight itself stays as it is, so it
saves no power. Why not the backlight: the screen (Waveshare 10.1DP-CAPLCD) takes brightness commands over its video cable (DDC/CI), but
this board's HDMI port gives Linux no such channel (no `ddc` under `/sys/class/drm/card0-HDMI-A-1`, nothing in `/sys/class/backlight`).
The screen's own buttons do change the backlight. The level is kept in `~/.config/deck-brightness.json`.

**3D world.** The button opens the PC's Open Range world in the same window; "Dispatcher" there comes back. View only: walk, drive and look, no
changes. It is drawn on the board (about 20 frames a second at 1920x1080, 22 at 1280x800, headless). It comes from a small read-only program on the PC
(`D:\Dispatch\cbm\world_window.py`), over an SSH link the PC opens to 127.0.0.1:8776 here; the PC's manager and its hub stay on the PC's
own address. When the PC is off the button says so. Not shown on other devices: the link ends on the board. Config: `world_view`.

**Files.** `deploy.sh [address]` copies everything and restarts the services; the old files stay beside the new as `.bak-<time>`.
`deckdispatch.json` -> `~/.config/deckdispatch/config.json`, `deckrouter.yaml` -> `~/.config/deckrouter/router.yaml`.
Tests: `python3 -m unittest test_selector test_deckdispatch test_brightness` in `deckdispatch/`.

## Which model (measured on the board, 2026-12-22; one run each, so a difference of one or two is noise)

| Model on the NPU | General (10) | Tool calls (8) | Code (18) | Tokens/s |
|---|---:|---:|---:|---:|
| **Qwen3.5-9B, thinking off (in use)** | 9 | 8 | 13 | 7.3 |
| Qwen3-4B-Instruct | 9 | 8 (3 in written form, which the dispatcher reads) | 13 | 12.9 |
| LFM2.5-8B-A1B, thinking on | 10 | 7 | 12 | 26 |
| LFM2.5-8B-A1B, thinking off | 5 | 3, made up results | 2 of 8 | 24 |
| Qwen3.5-4B, thinking off | 8 | 7 | 5 of 8 | 11.8 |

Code with the 9B, second set of ten: thinking off 8/10 at 20 s each; thinking capped at 400 tokens 9/10 at 89 s each (in use for
code); thinking uncapped took over 8 minutes on one question. Shell one-liners it writes still need a look.
To answer code faster: remove `"code"` from `local_extra`.

## Sealed labs (pentest / reverse engineering)

A pentest or RE task runs inside a throwaway Docker lab, never on the board itself: the dispatcher is the only door to it. A lab is
either air-gapped (`egress: none`) or sealed behind an egress gateway (`egress: gateway`) that reaches only owner-approved hosts.
See `../deckdispatch/lab.py` and `../deckdispatch/decklab/`.

- **Build the images once, on the board** (that one build needs internet): `bash ~/deckdispatch/decklab/build.sh`. It builds
  `decklab` - binutils (objdump/readelf/nm), gdb + gef, capstone/cstool, binwalk/foremost, upx, strace/ltrace, curl, python3 +
  pwntools, ~634 MB - and `deckgw`, a tiny tinyproxy gateway. Images live on the root disk; engagement data lives on the SSD.
- **Engagements** live at `/mnt/llm/engagements/<id>/`: `work/` is bind-mounted into the lab at `/work`; `log.jsonl` and
  `timeline.md` are the datalogger - every command with its output and exit, each file brought in or out, and each scope change.
- **API.** `POST /api/lab/open {"name"}` starts an engagement and its lab; `POST /api/lab/close {"id"}` tears down the lab, its
  gateway and network (the folder stays); `GET /api/lab/engagements` lists them. A task runs in a lab when `POST /api/dispatch`
  carries `{"engagement": "<id>"}`: it then gets only the lab tools and the sealed-lab prompt, and never goes to the PC.
- **Egress (phase 2).** With `egress: gateway` the lab sits on an internal Docker network with no route out; its only way out is a
  per-engagement tinyproxy whose allowlist starts empty (default-deny). The agent requests a target with the `scope_add` tool, the
  owner must approve each host (a `needs_approval` gate, whatever the task's standing grant), and only then can the lab reach it.
  `*.example.com` covers subdomains. Every approval is logged. With `egress: none` the lab has no network at all and `scope_add`
  does nothing.
- Config: the `labs` block in `deckdispatch.json` (enabled, dir, image, user `1000:1000`, `egress`, `gw_image`, memory/cpu caps).
  The lab runs as the deck user so loot and logs stay owner-writable.
- **On the page.** A **Labs** button opens a panel to start an engagement, see its state and allowlist, pick the active lab ("Work
  here") and close it. While a lab is active the composer shows a "Lab: <name>" chip and sends tasks into it; a lab task's card is
  tagged with the engagement, and each `scope_add` shows up as an Approve/Deny prompt naming the host.

## Tools the agent builds for itself

A small model wastes its steps working the same job out again from bare shell commands. With `"toolsmith": {"enabled": true}` in
`deckdispatch.json` (on for this board) a job that was worked out once is kept as a tool: a name, one sentence on when to use it,
its arguments and a bash script. It joins the agent's tool list beside the built-in ones, marked "built on this deck".

- **The agent builds one** by calling `make_tool` mid-task, and can call it in the same task. `forget_tool` deletes one.
- **The toolsmith builds one**: after a task that took two or more commands, a second short pass of the model is shown the request and
  the commands that worked, and writes a tool from them, or declines when the job was a one-off. The task's log says
  "built a tool for next time: <name>". It runs only when nothing else is waiting, and never for a lab task.
- A built tool is a shell script run as the board's user, which is what `run_command` already is: it has the same scope (`full`) and
  the same approval rules. No `sudo`; arguments reach the script as environment variables, never as text pasted into it.
- Each tool is one JSON file in `~/.local/share/deckdispatch/tools/` (at most 24). `GET /api/dispatch/tools` lists them;
  `POST /api/dispatch/tools/forget {"name": ...}` deletes one. **A built tool is not tested before it is kept** (only checked that bash
  can parse it), so read a new one once: the first one built here misread the temperature sensors and was corrected by hand.

Also for the small model: `list_services` (the user's services, failed system services and containers, in one call), 24 steps a task
on this board, and a task that runs out of steps now ends with what was found and done, in words, where it used to end as a failure.
