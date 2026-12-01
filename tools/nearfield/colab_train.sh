#!/usr/bin/env bash
# 在后台启动或接续训练。检查点在 Drive 的 nearfield/logs/nearfield_m 下，已有时自动接续。
set -euo pipefail

DRIVE=/content/drive/MyDrive/nearfield
NAME=nearfield_m
cd /content/fastenhancer

if [ -f "logs/$NAME/config.yaml" ]; then
  ARGS=(-n "$NAME")
else
  ARGS=(-n "$NAME" -c /content/nearfield/nearfield_m.yaml -f)
fi

nohup python train.py "${ARGS[@]}" >> "$DRIVE/logs/$NAME.out" 2>&1 &
echo "training started, pid $!"
