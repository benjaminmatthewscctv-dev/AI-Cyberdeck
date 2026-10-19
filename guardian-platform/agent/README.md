# Desktop sentinel

Watches a Windows (or Mac) PC for the *shape* of a scam in progress and records only that shape.

## What it collects (tier 0, always)
- Program starts: name, path, parent process, **who signed it and whether the signature is valid**
  (Windows `Get-AuthenticodeSignature`, macOS `codesign`). An unsigned remote-control tool spawned by a
  browser is the single strongest desktop signal there is.
- Window titles (redacted), whether a remote tool has a live outbound connection.
- From the browser extension, over localhost only: site visited, search query, download name,
  *type* of field focused (password / account / card…). Never the value.
- Clipboard **classification** only: "a crypto address is on the clipboard". Never the text.

## What it never collects
- Keystrokes, page content, form values, full-screen pixels, audio.
- Anything at all on a normal day: no session opens unless a hard rule or a high-severity anomaly fires.

## Tier 2 (off by default): one window-only capture
`python -m sentinel mode enforce --capture true` allows a single JPEG of the remote tool's *own
window* (never the screen) when an unsigned or unknown remote tool the person doesn't normally use
appears. It is downscaled, sealed into the envelope immediately, and never written to disk unsealed.

## Baseline
For the first 14 days it only learns: which programs, signed by whom, at what hours; which sites.
After that, a never-seen unsigned program or a first visit to a money site is an *anomaly* event.
The baseline lowers noise — it never suppresses the hard rules. Someone whose work IT uses TeamViewer
will not get a session for TeamViewer alone, but a bank site opened during any remote session is
never normal and always fires.

## Sessions
A session opens on the first trigger and closes after 20 minutes of quiet. At close:
1. every text field is redacted (`guardian_addons.redact`)
2. tags / sequence / score come from `guardian_addons.attackshape` — the same code the server runs
3. indicators (flagged domains, tool names, wallets) are pulled out for the takedown clusters
4. the full redacted event list is sealed to the **analysis** public key (not the server's)
5. shadow mode → written to `~/.guardian-agent/sessions.log` only; enforce mode → pushed

Push only, one server, mTLS client certificate, spooled locally if the box is unreachable.
If the server's analysis key ever changes, the agent refuses to send until you re-link — a
swapped key is exactly what a compromised server would try.

## Remote-access interrupt (area 4)
A remote-control tool, a screen share, or a money site opened under remote control is reported to the
server (`POST /api/f/computers/event`: machine name, tool, signed?, and a small context — nothing else).
When the reply says `interrupt`, or in enforce mode for the money-site case, a full-screen message
appears with two big buttons: **End session and call <contact>** (stops the tool's processes, posts
`ended`, shows the contact's number large) and **I started this myself** (posts `user_started`).
`python -m sentinel test-overlay` shows that screen with sample words and sends nothing;
`python -m sentinel status` prints the last computer event. Without tkinter (trimmed Python, headless
Linux) the message is only logged.

## Download guard, extension audit, clipboard swap (#13 / #14 / #15)
**Downloads.** When the extension reports a download, the sentinel waits for the file to finish in the
Downloads folder (Chrome's `.crdownload` gone, size unchanged for 2 s), moves it to
`~/.guardian-agent/quarantine/<id>/` (marked from the internet, execution denied), runs the server's
`filescan.analyze` locally (Defender, publisher signature, hash reputation, strings) on a worker thread,
posts the result to `POST /api/f/downloads/scan` (plus `machine` and the download's origin host) and
shows a small topmost window: verdict colour, the findings in plain words, **Keep it** / **Delete it**.
Keep releases the file back to Downloads, posts `/decision {decision: keep}` and starts a 24-hour watch:
processes running the kept file (or started by it — an installer's children) have their connections
named (recent sites from the browser, else a 1 s reverse lookup) and posted to `/observed {hosts}`; when
the server flags one, a second window asks **Keep it** / **Remove it** → `/final {decision: keep|uninstall}`.
Delete destroys the file and posts `/decision {decision: delete}`. Linux/macOS or no tkinter: logged, the
file stays in quarantine. `python -m sentinel test-download <file>` runs the whole thing on a *copy* of a
file and posts nothing.

**Extensions.** The browser extension lists its installed siblings weekly (and on each new install). The
sentinel scores them (every-site access, webRequest, tabs+scripting, nativeMessaging, sideloaded) and
posts `POST /api/f/computers/event {kind: "extension_risky", tool: <name>}` for risky ones, once a week
each; the server's reply can raise the interrupt screen like a remote tool. Benign names stay on the PC.

**Clipboard.** The clipboard is read every second as a *class* (crypto address / account number) plus a
hash and the first/last four characters — never the value. The same class changing to a different value
within 2 s is what clipboard-swapper malware does, so the overlay says "What you pasted is not what you
copied" with both ends of each value, and a session opens.

## Install
```
pip install -r requirements.txt
python -m sentinel link --server https://your-box --password <admin password> --name "Mom's PC" \
       --client-cert ~/pki/moms-pc.crt --client-key ~/pki/moms-pc.key --ca-cert ~/pki/guardian-ca.crt
python -m sentinel test-session          # synthetic scam through the whole pipeline, sends nothing
python -m sentinel test-download x.exe   # analyse a copy of a file + the Keep/Delete window, sends nothing
python -m sentinel run                   # shadow mode
```
Autostart on Windows: shortcut to `pythonw -m sentinel run` in `shell:startup`, or a logon scheduled task.
The extension needs "Local agent" enabled in its options page (default port 8377). The easy way: when linked, the
sentinel tells the server its loopback port and hook secret (`POST /api/agent/hook {machine, port, secret}` with its agent
token, at `run` start and every 6 hours; a failure is logged once at info level and retried in 30 minutes), and the admin
panel's **Quick setup → Link this browser** hands both to the extension, so nothing is pasted.

## Rollout
1. **Shadow for two weeks** on your own PC (that is also the baseline window). Read `sessions.log`.
   If a session opened on a normal day, that is a rule to tune before anyone else runs this.
2. `python -m sentinel mode enforce` on your own PC.
3. Only then a family member's PC — shadow first again, because their normal is not yours.
