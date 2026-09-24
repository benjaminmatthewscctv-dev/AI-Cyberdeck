import onnxruntime as ort, os
ort.set_default_logger_severity(1)
m = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "yolo11n.onnx")
try:
    s = ort.InferenceSession(m, providers=["DmlExecutionProvider", "CPUExecutionProvider"])
    print("providers in use:", s.get_providers())
except Exception as e: print("DML session failed:", e)
try:
    o = ort.SessionOptions(); o.enable_mem_pattern = False; o.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    s = ort.InferenceSession(m, o, providers=["DmlExecutionProvider"])
    print("with DML-recommended options:", s.get_providers())
except Exception as e: print("DML-only session failed:", e)
