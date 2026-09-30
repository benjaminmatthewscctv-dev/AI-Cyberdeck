# Analysis environment

The one machine that can open envelopes. It never runs the server and never accepts connections.

```
python -m analysis.keygen                       # once. analysis.key stays here; analysis.pub goes in the server env
./analysis/export.sh user@your-box ~/guardian-analysis/inbox    # SSH + scp, no HTTP route exists
python -m analysis.derive                       # opens envelopes -> sessions.jsonl (training set) + patterns.json
python -m analysis.upload --server https://your-box --password ... --patterns ~/guardian-analysis/derived/patterns.json
```
Run from the `guardian-platform` directory.

## Rules that survive everything
- `analysis.key` is created here and backed up offline. It is never copied to the VPS, a laptop that
  travels, or a cloud drive.
- `sessions.jsonl` is the corpus. Encrypted volume at rest; this box has no inbound ports.
- `patterns.json` is the only thing that goes back up, and it contains counts, not content.
- When the key rotates, agents refuse to send until re-linked (`sentinel link`). That is deliberate.

## What derive.py tells you
- **pairs / lift** — tags that co-occur far more than chance are candidates for combo bonuses in
  `attackshape.py` (the way `cues.py` already does for calls).
- **weight_suggestions** — tags that fire in low-score sessions are your false-alarm candidates;
  rare tags seen only in high-score sessions are under-weighted. Change `TAGS` in `attackshape.py`,
  regenerate `mobile/lib/cues.dart`, redeploy. Server, phone and agent stay in lockstep because they
  share the file.
- **tools / signer** — the rebranded and cracked remote tools you will never find on a public list.
- **captures/** — review, note the tool, delete the JPEG.
