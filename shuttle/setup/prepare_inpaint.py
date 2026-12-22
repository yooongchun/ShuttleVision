"""Convert the official TrackNetV3 InpaintNet checkpoint (.pt) to a local ONNX graph.

Run once, with torch and onnx installed in the project interpreter:

    python -m pip install torch onnx==1.23.2
    python -I shuttle/setup/prepare_inpaint.py path/to/InpaintNet_best.pt

Writes ``models/inpaintnet_cpu.onnx`` plus ``models/inpaintnet.sha256`` (the
digest the runtime verifies against). The exported graph mirrors the official
``InpaintNet.forward`` but takes a single ``(N, 3, L)`` tensor whose channels are
``[x_norm, y_norm, mask]`` along the sequence and returns rectified normalized
coordinates as ``(N, 2, L)``. The sequence length is dynamic so the runtime can
feed a whole match in one call.
"""

import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from shuttle.runtime_paths import MODELS


def build():
    import torch
    import torch.nn as nn

    class Conv1DBlock(nn.Module):
        """Conv1D + LeakyReLU (padding='same' == pad 1 for kernel 3)."""

        def __init__(self, in_dim, out_dim):
            super().__init__()
            self.conv = nn.Conv1d(in_dim, out_dim, kernel_size=3, padding=1, bias=True)
            self.relu = nn.LeakyReLU()

        def forward(self, x):
            return self.relu(self.conv(x))

    class Double1DConv(nn.Module):
        """Conv1DBlock x 2."""

        def __init__(self, in_dim, out_dim):
            super().__init__()
            self.conv_1 = Conv1DBlock(in_dim, out_dim)
            self.conv_2 = Conv1DBlock(out_dim, out_dim)

        def forward(self, x):
            return self.conv_2(self.conv_1(x))

    class InpaintNet(nn.Module):
        def __init__(self):
            super().__init__()
            self.down_1 = Conv1DBlock(3, 32)
            self.down_2 = Conv1DBlock(32, 64)
            self.down_3 = Conv1DBlock(64, 128)
            self.buttleneck = Double1DConv(128, 256)
            self.up_1 = Conv1DBlock(384, 128)
            self.up_2 = Conv1DBlock(192, 64)
            self.up_3 = Conv1DBlock(96, 32)
            self.predictor = nn.Conv1d(32, 2, kernel_size=3, padding=1)
            self.sigmoid = nn.Sigmoid()

        def forward(self, x, m):
            x = torch.cat([x, m], dim=2)  # (N, L, 3)
            x = x.permute(0, 2, 1)  # (N, 3, L)
            x1 = self.down_1(x)
            x2 = self.down_2(x1)
            x3 = self.down_3(x2)
            x = self.buttleneck(x3)
            x = torch.cat([x, x3], dim=1)
            x = self.up_1(x)
            x = torch.cat([x, x2], dim=1)
            x = self.up_2(x)
            x = torch.cat([x, x1], dim=1)
            x = self.up_3(x)
            x = self.sigmoid(self.predictor(x))
            return x.permute(0, 2, 1)  # (N, L, 2)

    class Wrapped(nn.Module):
        """Single-input wrapper matching the runtime contract: (N, 3, L) -> (N, 2, L)."""

        def __init__(self, net):
            super().__init__()
            self.net = net

        def forward(self, seq):
            x = seq[:, :2, :].permute(0, 2, 1)
            m = seq[:, 2:, :].permute(0, 2, 1)
            return self.net(x, m).permute(0, 2, 1)

    return InpaintNet, Wrapped


def main():
    if len(sys.argv) != 2:
        raise SystemExit("用法: python -I shuttle/setup/prepare_inpaint.py path/to/InpaintNet_best.pt")
    src = Path(sys.argv[1])
    if not src.is_file():
        raise SystemExit(f"找不到检查点文件: {src}")
    import torch

    ckpt = torch.load(str(src), map_location="cpu")
    state = ckpt["model"]
    if any(k.startswith("module.") for k in state):
        state = {k[len("module."):]: v for k, v in state.items()}
    seq_len = int(ckpt.get("param_dict", {}).get("seq_len", 16))
    InpaintNet, Wrapped = build()
    net = InpaintNet()
    net.load_state_dict(state)
    net.eval()
    wrapped = Wrapped(net)
    wrapped.eval()
    out = MODELS / "inpaintnet_cpu.onnx"
    out.parent.mkdir(parents=True, exist_ok=True)
    torch.onnx.export(
        wrapped,
        torch.zeros(1, 3, seq_len, dtype=torch.float32),
        str(out),
        input_names=["seq"],
        output_names=["rectified"],
        dynamic_axes={"seq": {0: "batch", 2: "length"},
                      "rectified": {0: "batch", 2: "length"}},
        opset_version=17,
        dynamo=False,
    )
    payload = out.read_bytes()
    (MODELS / "inpaintnet.sha256").write_text(
        hashlib.sha256(payload).hexdigest() + "\n", encoding="ascii"
    )
    print("InpaintNet ONNX ->", out, "seq_len", seq_len)


if __name__ == "__main__":
    main()
