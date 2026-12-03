#!/usr/bin/env bash
# 导出 v3 流式 ONNX（wav_in [1,256] + cache 接口，IR version <= 9 兼容本机 onnxruntime 1.15.1）。
set -euo pipefail

NAME="${1:-nearfield_l256}"
OUT_NAME="${2:-$NAME}"
DRIVE=/content/drive/MyDrive/nearfield
OUT="$DRIVE/export_v3"
mkdir -p "$OUT"
cd /content/fastenhancer

CUDA_VISIBLE_DEVICES="" PYTHONPATH=. python scripts/export_onnx.py -n "$NAME" --onnx-path "$OUT/${OUT_NAME}.onnx" --optimization onnxsim
python - "$OUT/${OUT_NAME}.onnx" <<'EOF'
import sys, onnx
p = sys.argv[1]
m = onnx.load(p)
if m.ir_version > 9:
    m.ir_version = 9
    onnx.save(m, p)
print("exported", p, "ir_version=", m.ir_version, "opset=", [o.version for o in m.opset_import])
EOF
ls -lh "$OUT/${OUT_NAME}.onnx"
