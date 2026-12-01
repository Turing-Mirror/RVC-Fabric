#!/usr/bin/env bash
# 在 Colab GPU 机器上准备近场模型训练：装依赖、取 FastEnhancer、准备数据和房间响应库。
# 前提：Google Drive 已挂载到 /content/drive；本目录的文件已上传到 /content/nearfield。
# 可重复运行：已完成的步骤会跳过；数据和日志存在 Drive 上，换机器后接着用。
set -euo pipefail

DRIVE=/content/drive/MyDrive/nearfield
SRC=/content/nearfield
FE=/content/fastenhancer
FE_COMMIT=85d98a689a85b956dec384f258b075859ca50263

mkdir -p "$DRIVE/data" "$DRIVE/logs" /content/data

apt-get -qq update >/dev/null && apt-get -qq install -y aria2 ffmpeg >/dev/null

if [ ! -d "$FE" ]; then
  git clone -q https://github.com/aask1357/fastenhancer "$FE"
  git -C "$FE" checkout -q "$FE_COMMIT"
fi

# FastEnhancer 要求 PyTorch 2.7.1（2.8 导出流式 ONNX 失败，见其安装文档）。
if ! python -c "import torch,sys; sys.exit(0 if torch.__version__.startswith('2.7.1') else 1)" 2>/dev/null; then
  pip install -q torch==2.7.1+cu128 torchaudio==2.7.1+cu128 --index-url https://download.pytorch.org/whl
fi
pip install -q matplotlib tensorboard scipy librosa unidecode einops cython tqdm pyyaml pesq pystoi \
  torch-pesq torchmetrics soundfile onnx onnxsim onnxscript onnxruntime

# 注册近场数据集。
cp "$SRC/nearfield_data.py" "$FE/utils/data/nearfield_data.py"
if ! grep -q NearField "$FE/utils/data/__init__.py"; then
  python - "$FE/utils/data/__init__.py" <<'EOF'
import sys
p = sys.argv[1]
s = open(p).read()
s = s.replace(
    '    elif dataset == "ShardOnTheFly":',
    '    elif dataset == "NearField":\n'
    '        from .nearfield_data import NearFieldDataset\n'
    '        _Dataset, _collate = NearFieldDataset, collate\n'
    '    elif dataset == "ShardOnTheFly":', 1)
open(p, "w").write(s)
EOF
fi

# 检查点与日志直接写到 Drive。
if [ ! -L "$FE/logs" ]; then
  rm -rf "$FE/logs"
  ln -s "$DRIVE/logs" "$FE/logs"
fi

python "$SRC/prepare.py" --out /content/data --archive "$DRIVE/data" --work /content/work

# 房间响应库：训练 4000 个房间，验证 100 个（不同随机种子）。
for spec in "train 4000 0" "valid 100 1"; do
  set -- $spec
  if [ ! -f "$DRIVE/data/rir_$1.npz" ]; then
    python -c "import sys; sys.path.insert(0, '$SRC'); import nearfield_data as n; n.build_rir_bank('/content/data/rir_$1.npz', rooms=$2, seed=$3)"
    cp "/content/data/rir_$1.npz" "$DRIVE/data/"
  else
    cp "$DRIVE/data/rir_$1.npz" /content/data/
  fi
done

echo "setup complete"
