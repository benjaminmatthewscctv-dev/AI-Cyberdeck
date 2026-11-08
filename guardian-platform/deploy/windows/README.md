# Guardian on the home PC (Windows 11)

`install.ps1` is re-runnable and does everything except the firewall (which needs an elevated shell:
`firewall.ps1`). What it leaves behind, all under `%LOCALAPPDATA%\guardian-sentinel\`:

| | |
|---|---|
| `venv\` | Python 3.12 with the server and sentinel requirements |
| `analysis\analysis.key`, `analysis.pub` | the analysis keypair; the private half never leaves this PC (back it up offline) |
| `server.env` | the server's configuration, loaded by `launch.py` (edit, then restart the `guardian-server` task) |
| `data\` | SQLite database, feeds, `admin_password.txt`, `session.key` |
| `logs\server.log`, `logs\sentinel.log` | rotating logs (pythonw has no console) |
| `extension-token.txt`, `extension-hook-secret.txt` | paste into the extension's options page |
| `peer-token-for-pi5.txt` | paste into the Pi 5's admin panel so it can pull this node's knowledge |

Scheduled tasks (Task Scheduler Library): `guardian-server` and `guardian-sentinel`, at logon, restarted
every minute if they stop. Task Scheduler refuses to start tasks from a sandboxed session, so the first
run was started directly; from the next sign-in the tasks own both processes.

Windows' Internet Connection Sharing service holds `0.0.0.0:53`, so `server.env` lists the LAN,
Tailscale and loopback addresses in `DNS_BIND` instead of `0.0.0.0`. If the PC's LAN address changes,
update that line.

Sentinel commands run from `guardian-platform\agent` with `GUARDIAN_SRC` pointing at `guardian-platform\guardian`:
```
set GUARDIAN_SRC=E:\salavage\AI-Cyberdeck\guardian-platform\guardian
%LOCALAPPDATA%\guardian-sentinel\venv\Scripts\python -m sentinel status
%LOCALAPPDATA%\guardian-sentinel\venv\Scripts\python -m sentinel mode enforce
%LOCALAPPDATA%\guardian-sentinel\venv\Scripts\python -m sentinel hook
```

Database backups: every night at `BACKUP_HOUR` (default 3:00) and at start-up when the newest copy is more
than a day old, the server copies every `*.db` in `data\` with SQLite's online backup to
`data\backups\daily\<day>\` (14 kept) and the week's first to `data\backups\weekly\<year>-W<week>\` (8 kept).
`BACKUP_DIR` moves them (for example to a second drive). Quick setup shows the last copy. The key files in
`data\` are not part of it: keep `session.key`, `exposure_ids.key` and `app_signing.key` with any off-machine copy.
```
cd /d E:\salavage\AI-Cyberdeck\guardian-platform\guardian
E:\Guardian\sentinel\venv\Scripts\python -m guardian.backup --data-dir E:\Guardian\sentinel\data list
E:\Guardian\sentinel\venv\Scripts\python -m guardian.backup --data-dir E:\Guardian\sentinel\data now
rem restore: stop the server first (it refuses while port 8080 answers), then start the task again
schtasks /End /TN guardian-server
E:\Guardian\sentinel\venv\Scripts\python -m guardian.backup --data-dir E:\Guardian\sentinel\data restore 2026-11-08
schtasks /Run /TN guardian-server
```
The databases it replaces stay next to them as `*.pre-restore-<time>`.
