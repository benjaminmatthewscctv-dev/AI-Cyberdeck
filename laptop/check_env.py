"""check_env - does the laptop's deckd-ml environment see the GPU? (run with deckd-ml\venv\Scripts\python.exe)"""
import platform, torch, torch_directml, onnxruntime as ort, sklearn, pyarrow, ultralytics
print("python", platform.python_version(), "| torch", torch.__version__, "| sklearn", sklearn.__version__, "| pyarrow", pyarrow.__version__,
      "| ultralytics", ultralytics.__version__)
print("DirectML devices:", [torch_directml.device_name(i) for i in range(torch_directml.device_count())])
x = torch.randn(2048, 2048, device=torch_directml.device()); print("GPU matmul ok:", float((x @ x).sum().cpu()) != 0)
print("onnxruntime", ort.__version__, "providers:", ort.get_available_providers())
