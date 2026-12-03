#!/usr/bin/env bash
# 启动或续训 v3 近场模型；自动按当前 GPU 显存与 CPU 核数适配 batch_size 与 num_workers。
set -euo pipefail

NAME="${1:-nearfield_l256}"
CFG="${2:-/content/nearfield/nearfield_l256.yaml}"
cd /content/fastenhancer

if [ ! -f "logs/$NAME/config.yaml" ]; then
  mkdir -p "logs/$NAME"
  python - "$CFG" "logs/$NAME/config.yaml" <<'EOF'
import os, sys, yaml, torch
src, dst = sys.argv[1], sys.argv[2]
with open(src, "r", encoding="utf-8") as f:
    cfg = yaml.safe_load(f)
vram_gb = torch.cuda.get_device_properties(0).total_memory / (1024**3) if torch.cuda.is_available() else 0.0
cpus = os.cpu_count() or 2
if vram_gb < 20.0:
    cfg["train"]["batch_size"] = 32
    cfg["valid"]["batch_size"] = 32
    cfg["train"]["save_interval"] = 1
    cfg["data"]["train"]["length"] = 8192
    cfg["train"]["max_epochs"] = 120
else:
    cfg["train"]["batch_size"] = 64
    cfg["valid"]["batch_size"] = 64
    cfg["train"]["save_interval"] = 2
    cfg["data"]["train"]["length"] = 16384
    cfg["train"]["max_epochs"] = 120
cfg["train"]["num_workers"] = min(cfg["train"].get("num_workers", 8), max(2, cpus))
cfg["valid"]["num_workers"] = min(cfg["valid"].get("num_workers", 4), max(1, cpus // 2))
with open(dst, "w", encoding="utf-8") as f:
    yaml.safe_dump(cfg, f, sort_keys=False)
print(f"[train_v3] GPU VRAM={vram_gb:.1f}GB CPUs={cpus} -> bs={cfg['train']['batch_size']} workers={cfg['train']['num_workers']} len={cfg['data']['train']['length']} epochs={cfg['train']['max_epochs']}", flush=True)
EOF
fi

exec python train.py -n "$NAME"
