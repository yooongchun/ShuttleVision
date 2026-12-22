"""Adapt the pinned FP16 ONNX export for OpenCV 5 CPU. Run with python -I."""

import sys
import hashlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from shuttle.runtime_paths import WORK, MODELS
import numpy as np

sys.path.append(str(WORK / "pose/pylibs"))
import onnx
from onnx import numpy_helper as tensor

sha = "248dc95209cb7d7b6951d9c43221d4725d17034543930cecb555ac926f9cc491"
source = Path(sys.argv[1]).read_bytes()
if hashlib.sha256(source).hexdigest() != sha:
    raise ValueError("Unexpected TrackNetV3 weights")
m = onnx.load_model_from_string(source)
g = m.graph
for init in g.initializer:
    assert not init.external_data
    init.CopyFrom(tensor.from_array(tensor.to_array(init).astype("float32"), init.name))
# Fold constants to initializer tensors; all casts in this specific export are FP16/FP32.
alias = {}
nodes = []
for n in g.node:
    for j, x in enumerate(n.input):
        n.input[j] = alias.get(x, x)
    if n.op_type == "Cast":
        assert n.attribute[0].i in (1, 10)
        alias[n.output[0]] = n.input[0]
    elif n.op_type == "Constant":
        scales = tensor.to_array(n.attribute[0].t).astype("float32")
        assert np.array_equal(scales, [1, 1, 2, 2])
        g.initializer.append(tensor.from_array(scales, n.output[0]))
    else:
        nodes.append(n)
g.output[0].name = alias.get(g.output[0].name, g.output[0].name)
del g.node[:]
g.node.extend(nodes)
del g.value_info[:]
onnx.checker.check_model(m)
out = MODELS / "tracknet3_cpu.onnx"
out.parent.mkdir(parents=True, exist_ok=True)
from shuttle.engines.tracknet import DIGEST

payload = m.SerializeToString()
if hashlib.sha256(payload).hexdigest() != DIGEST:
    raise ValueError("Unexpected CPU graph; check ONNX version before using the model")
out.write_bytes(payload)
print("CPU ONNX", DIGEST)
