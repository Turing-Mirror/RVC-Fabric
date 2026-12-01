#!/usr/bin/env bash
# 把最新检查点导出成流式 ONNX（wav_in + cache 接口），存到 Drive 的 nearfield/export。
set -euo pipefail

DRIVE=/content/drive/MyDrive/nearfield
NAME=nearfield_m
OUT="$DRIVE/export"
mkdir -p "$OUT"
cd /content/fastenhancer
python scripts/export_onnx.py -n "$NAME" --onnx-path "$OUT/$NAME.onnx" --test-streaming
ls -la "$OUT"
