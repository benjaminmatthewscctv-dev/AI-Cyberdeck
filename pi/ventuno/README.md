# The dispatcher on the VENTUNO Q

Page: http://127.0.0.1:8145/ on the board (Dispatcher icon on its desktop), or http://<board's address>:8145/ from another
device on the same network with the board's token (`~/.config/deckdispatch/token`). Tailscale is not needed.

**Selector.** *Main PC*: the PC's models answer (home network address, then `LAPTOP-R4UVUE36.local`, then Tailscale as a
spare). *Offline*: the board's own model on its NPU; nothing goes to the PC. Neither falls over to the other. The choice
survives a restart. Also "go offline" / "use the main PC" as a request, or `POST /api/dispatch/mode {"mode": "offline"}`.
Main PC mode unloads the board's model (about 7 GB). "Offline" does not cut the internet: web search still works if there is any.

**BiMo.** Offline uses port 9998, BiMo's brain port. When `~/bimo/node.sh up` runs, the dispatcher shares BiMo's 9B and never stops it.

**Files.** `deploy.sh [address]` copies everything and restarts the services; the old files stay beside the new as `.bak-<time>`.
`deckdispatch.json` -> `~/.config/deckdispatch/config.json`, `deckrouter.yaml` -> `~/.config/deckrouter/router.yaml`.
Tests: `python3 -m unittest test_selector test_deckdispatch` in `deckdispatch/`.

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
