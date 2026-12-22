"""Optional accelerators with the same single-input/output interface as OpenCV DNN."""

import importlib.util
import os
import sys
import time
from pathlib import Path

import numpy as np

from ..runtime_paths import ROOT

LOCAL = ROOT / "tools" / "intel"
if LOCAL.is_dir():
    sys.path.append(str(LOCAL))


def preference():
    return os.getenv("SHUTTLE_DEVICE", "auto").lower()


def available():
    return [m for m in ("openvino", "onnxruntime") if importlib.util.find_spec(m)]


class Network:
    def __init__(self, payload, cv):
        self.payload = payload
        self.cv = cv
        self.backend = "OpenCV CPU"
        self.run = None
        self.tensor = None

    def setInput(self, tensor):
        self.tensor = tensor

    def _opencv(self):
        net = self.cv.dnn.readNetFromONNX(np.frombuffer(self.payload, dtype=np.uint8))
        self.backend = "OpenCV CPU"

        def forward(x):
            net.setInput(x)
            return net.forward()

        return forward

    def _openvino(self, device):
        import openvino as ov

        core = ov.Core()
        if device == "AUTO":
            device = "GPU" if "GPU" in core.available_devices else "CPU"
        model = core.read_model(self.payload, b"")
        model.reshape({0: list(self.tensor.shape)})
        compiled = core.compile_model(model, device, {"PERFORMANCE_HINT": "LATENCY"})
        self.backend = "OpenVINO " + device
        return lambda x: compiled([x])[0]

    def _ort(self, name):
        import onnxruntime as ort

        providers = ort.get_available_providers()
        choices = {
            "cuda": "CUDAExecutionProvider",
            "coreml": "CoreMLExecutionProvider",
            "ort": "CPUExecutionProvider",
        }
        wanted = choices.get(name) or next((p for p in choices.values() if p in providers), None)
        if not wanted or wanted not in providers:
            raise RuntimeError("Provider unavailable")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = min(6, os.cpu_count() or 2)
        session = ort.InferenceSession(self.payload, opts, providers=[wanted])
        self.backend = "ORT " + session.get_providers()[0].replace("ExecutionProvider", "")
        key = session.get_inputs()[0].name
        return lambda x: session.run(None, {key: x})[0]

    def forward(self):
        if self.run is None:
            pref = preference()
            installed = available()
            try:
                if pref in ("gpu", "cpu", "npu") or (pref == "auto" and "openvino" in installed):
                    self.run = self._openvino(pref.upper())
                elif pref in ("coreml", "cuda", "ort") or (
                    pref == "auto" and "onnxruntime" in installed
                ):
                    self.run = self._ort(pref)
            except Exception as exc:
                print(f"Accelerator unavailable, using OpenCV: {exc}", file=sys.stderr)
            if self.run is None:
                self.run = self._opencv()
        try:
            y = self.run(self.tensor)
            if not np.isfinite(y).all():
                raise ValueError("Non-finite model output")
            return y
        except Exception as exc:
            if self.backend == "OpenCV CPU":
                raise
            print(f"{self.backend} failed, retrying on CPU: {exc}", file=sys.stderr)
            self.run = self._opencv()
            return self.run(self.tensor)


def progress(net, started, n, total):
    elapsed = time.monotonic() - started
    text = f"{net.backend} · {n}/{total} 帧"
    if n >= 48 and total > n:
        text += f" · 本步约剩 {round(elapsed * (total - n) / n)} 秒"
    return text
