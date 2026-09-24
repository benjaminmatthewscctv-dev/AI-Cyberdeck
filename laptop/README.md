# The home PC's ML side (LAPTOP-R4UVUE36)

The home PC ("laptop" - a desktop with an AMD Radeon RX 9070 XT, Ryzen 7 7700, 64 GB) does the deck's heavy vision and training
work. deckhub reaches it over Tailscale only: `ssh laptop` on the Pi (user benmr, deckhub's key, port 22 open to 100.64.0.0/10 only;
`tools/laptop_enable_ssh.ps1` set that up).

Everything lives in `C:\Users\benmr\deckd-ml`:

| | |
|---|---|
| `venv\` | Python 3.12 (torch-directml needs <= 3.12): torch 2.4.1 + torch-directml, onnxruntime-directml, ultralytics, scikit-learn, pyarrow, pandas |
| `token` | the deck token (copied from deckhub, never printed) |
| `person_detector.py` | YOLO11s (ONNX, confidence cut-off 0.45; YOLO11n before 2026-09-24) on the Radeon via DirectML, ~12 ms per frame. `POST /detect` (JPEG) -> people + boxes, port 8120 on the Tailscale address + localhost, token required. Task **deckd-detector** starts it at logon and restarts it. Used by deckhub's `vision-labeler` every 10 s. |
| `train_csi.py` | pulls deckhub's dataset (`pull_dataset.py` -> `%USERPROFILE%\deck-dataset`), computes per-window CSI features (amplitude variation, change rate, breathing/heart-band power, RSSI), trains presence / people / moving / heart rate / respiratory rate / steps models, scores them by chunk-grouped cross-validation next to a trivial baseline, and saves `models\csi_*.joblib` + `reports\report_*.json`. `--cnn` adds a small 1-D CNN on the Radeon. Task **deckd-train** runs it daily at 04:30. |
| `install_laptop.ps1` | exports the model (`export_model.py`), firewall rule, both scheduled tasks. Re-runnable. |
| `export_model.py` | exports a YOLO model to ONNX and reinstalls onnxruntime-directml afterwards (see Gotcha) |
| `compare_models.py` | two models side by side on a folder of frames: counts, scores, ms per frame |
| `check_env.py`, `dml_check.py` | quick checks that DirectML sees the GPU (torch and onnxruntime) |

Deploy from this repo (through the Pi): `scp laptop/<file> techup-dev0@deckhub:/tmp/` then on the Pi `scp /tmp/<file> laptop:deckd-ml/`.

## Gotcha

Exporting with Ultralytics auto-installs the **CPU** `onnxruntime`, which replaces `onnxruntime-directml` (same module name) - the
detector then silently runs on the CPU (`/health` shows `CPUExecutionProvider`). Fix:
`venv\Scripts\python -m pip uninstall -y onnxruntime` and `pip install --force-reinstall --no-deps onnxruntime-directml==1.24.4`.

## First training run (2026-09-24)

145 labelled windows (65 camera people, 65 camera motion, 15 steps) in 3 chunks: every model at chance (balanced accuracy ~0.5) -
expected with 9 empty-room windows from one chunk and no heart-rate overlap yet. The recorder now also records a quarter of the
empty time, and the wearable/camera labels keep coming; the nightly run's reports show when the models start beating the baseline.
