# Big models on the home PC, over Tailscale

The UNO Q runs small models itself. For larger ones, deckd can use any OpenAI-compatible server on another machine; with Tailscale that
machine is reachable from anywhere under a fixed name, encrypted, without opening ports on the home router.
The deck side is already in place: the `home` profile in `config.yaml` (DECK page button **Home AI**, or `deckctl.py profile home`).
When the home PC cannot be reached, deckd says so and falls back to the local `chat` profile by itself.

## 1. Home PC (the machine with the GPU)

1. Install Tailscale from https://tailscale.com/download and sign in.
2. Install a model server. Ollama is the least work (https://ollama.com/download), then for example:
   ```
   ollama pull qwen2.5:14b
   ollama pull llama3.2-vision        (optional: a model that can see, for the camera)
   ```
3. Let it listen on the tailnet, not only on localhost. Windows: add a *user environment variable* `OLLAMA_HOST` = `0.0.0.0:11434`,
   then quit Ollama from the tray and start it again. (Linux: `systemctl edit ollama` -> `Environment=OLLAMA_HOST=0.0.0.0:11434`.)
   Windows Firewall may ask once - allow it on private networks. Only devices in your tailnet (and your LAN) can reach it.
4. Note the PC's Tailscale name or address: `tailscale status` (a name like `home-pc`, an address like `100.x.y.z`).

LM Studio ("Local Server", port 1234, enable "Serve on local network") or llama.cpp's `llama-server --host 0.0.0.0` work the same way;
only the port in the endpoint changes.

## 2. UNO Q

```
ssh arduino@Pansie.local
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up            # prints a login link - open it and approve the device in your account
tailscale status             # the home PC must be listed
curl http://HOME-PC:11434/v1/models        # must answer with a JSON list of models
```

If the name does not resolve on the board, use the `100.x.y.z` address instead (or enable MagicDNS in the Tailscale admin console).

## 3. Point the deck at it

`nano ~/.config/deckd/config.yaml` on the UNO Q (this file survives updates) and add:

```yaml
ai:
  profiles:
    home:
      endpoint: "http://HOME-PC:11434"     # Tailscale name or 100.x address of the home PC
      model: "qwen2.5:14b"                 # exactly as `ollama list` shows it
      vision: false                        # true for a vision model: camera snapshots then go to the home PC
  # default_profile: home                  # optional: start on the home PC, fall back to local when it is unreachable
```

then `systemctl --user restart deckd`. Switch with the **Home AI** button on the GIGA's DECK page, the web dashboard, or
`python tools/deckctl.py profile home`. The dashboard shows `home · ready` with the model and host, or the fallback notice.

Voice stays local: speech-to-text and text-to-speech run on the UNO Q, only the text conversation goes to the home PC.
