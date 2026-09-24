"""export_model - exports an Ultralytics YOLO model to ONNX for person_detector.py, then puts the GPU runtime back.

  deckd-ml\\venv\\Scripts\\python.exe export_model.py yolo11s

Ultralytics' export auto-installs the CPU "onnxruntime", which replaces onnxruntime-directml (same module name) and silently moves
the detector to the CPU - so this reinstalls onnxruntime-directml afterwards and checks that DirectML is available again.
"""
import os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
name = sys.argv[1] if len(sys.argv) > 1 else "yolo11s"
models = os.path.join(HERE, "models"); os.makedirs(models, exist_ok=True)
target = os.path.join(models, name + ".onnx")
if not os.path.exists(target):
    os.chdir(models)
    from ultralytics import YOLO
    out = YOLO(name + ".pt").export(format="onnx", imgsz=640, simplify=True)
    if os.path.abspath(out) != target: os.replace(out, target)
print("model:", target, os.path.getsize(target), "bytes")
pip = [sys.executable, "-m", "pip", "-q"]
subprocess.run(pip + ["uninstall", "-y", "onnxruntime"], capture_output=True)
subprocess.run(pip + ["install", "--force-reinstall", "--no-deps", "onnxruntime-directml==1.24.4"], capture_output=True)
out = subprocess.run([sys.executable, "-c", "import onnxruntime as o; print(o.get_available_providers())"], capture_output=True, text=True)
print("providers:", out.stdout.strip())
