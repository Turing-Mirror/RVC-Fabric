#!/usr/bin/env bash
# v3 近场模型 Colab 环境准备脚本：安装依赖、拉取 FastEnhancer、注册 v3 数据与损失、恢复数据存档、构建 v3 RIR 库。
set -euo pipefail

DRIVE=/content/drive/MyDrive/nearfield
SRC=/content/nearfield
FE=/content/fastenhancer
FE_COMMIT=85d98a689a85b956dec384f258b075859ca50263

mkdir -p "$DRIVE/data" "$DRIVE/logs" "$DRIVE/export_v3" /content/data /content/work

apt-get -qq update >/dev/null && apt-get -qq install -y aria2 ffmpeg >/dev/null

if [ ! -d "$FE" ]; then
  git clone -q https://github.com/aask1357/fastenhancer "$FE"
  git -C "$FE" checkout -q "$FE_COMMIT"
fi

if ! python -c "import torch,sys; sys.exit(0 if torch.__version__.startswith('2.7.1') else 1)" 2>/dev/null; then
  pip install -q torch==2.7.1+cu128 torchaudio==2.7.1+cu128 --index-url https://download.pytorch.org/whl/cu128
fi
pip install -q matplotlib tensorboard scipy librosa unidecode einops cython tqdm pyyaml pesq pystoi \
  torch-pesq torchmetrics soundfile onnx onnxsim onnxscript onnxruntime

# 注册 v3 近场数据集与 NearFieldSNR 损失。
cp "$SRC/nearfield_data_v3.py" "$FE/utils/data/nearfield_data_v3.py"
cp "$SRC/nearfield_losses.py" "$FE/nearfield_losses.py"

python - "$FE/utils/data/__init__.py" "$FE/wrappers/ns.py" <<'EOF'
import sys

p_data, p_ns = sys.argv[1], sys.argv[2]
s = open(p_data).read()
if 'NearFieldV3' not in s:
    s = s.replace(
        '    elif dataset == "ShardOnTheFly":',
        '    elif dataset == "NearFieldV3":\n'
        '        from .nearfield_data_v3 import NearFieldV3Dataset\n'
        '        _Dataset, _collate = NearFieldV3Dataset, collate\n'
        '    elif dataset == "ShardOnTheFly":',
        1,
    )
    open(p_data, "w").write(s)

s2 = open(p_ns).read()
if 'import nearfield_losses' not in s2:
    s2 = s2.replace(
        'from losses import Losses',
        'from losses import Losses\nimport nearfield_losses  # noqa: F401',
        1,
    )
    open(p_ns, "w").write(s2)
EOF

if [ ! -L "$FE/logs" ]; then
  rm -rf "$FE/logs"
  ln -s "$DRIVE/logs" "$FE/logs"
fi

# 恢复已归档的商业许可语音与噪声数据集（aishell3, vctk, librittsr, musan_noise, dns_freesound）。
python "$SRC/prepare.py" --out /content/data --archive "$DRIVE/data" --work /content/work

# 可选下载 OpenSLR SLR28 真实 RIR（Apache-2.0, 1.3 GB）以增强真实房间泛化能力。
SLR28_DIR=/content/data/slr28_real_rir
if [ ! -f "$SLR28_DIR/.done" ]; then
  if [ -f "$DRIVE/data/slr28_real_rir.tar" ]; then
    echo "[slr28] restoring from Drive"
    tar -xf "$DRIVE/data/slr28_real_rir.tar" -C /content/data
  else
    echo "[slr28] downloading OpenSLR SLR28 (Apache-2.0) real RIRs..."
    aria2c -x8 -s8 -c -q -d /content/work/dl -o rirs_noises.zip https://www.openslr.org/resources/28/rirs_noises.zip
    mkdir -p "$SLR28_DIR"
    python - /content/work/dl/rirs_noises.zip "$SLR28_DIR" <<'EOF'
import sys, zipfile
from pathlib import Path
zpath, dst = Path(sys.argv[1]), Path(sys.argv[2])
n = 0
with zipfile.ZipFile(zpath) as z:
    for m in z.namelist():
        if "real_rirs_isotropic_noises/" in m and m.lower().endswith(".wav") and "noise" not in Path(m).name.lower():
            out = dst / Path(m).name
            out.write_bytes(z.read(m))
            n += 1
(dst / "LICENSE.txt").write_text("OpenSLR SLR28 real RIRs: Apache-2.0\nsource: https://www.openslr.org/resources/28/rirs_noises.zip\n")
(dst / ".done").write_text(f"ok {n}\n")
print(f"[slr28] extracted {n} real RIR wavs", flush=True)
EOF
    rm -f /content/work/dl/rirs_noises.zip
    tar -cf /content/work/slr28_real_rir.tar -C /content/data slr28_real_rir
    cp /content/work/slr28_real_rir.tar "$DRIVE/data/slr28_real_rir.tar"
    rm -f /content/work/slr28_real_rir.tar
  fi
fi

# 构建 v3 校准 RIR 库（near / med / far 三池 + SLR28 实测 RIR）。
if [ ! -f "$DRIVE/data/rir_train_v3.npz" ]; then
  python -c "import sys; sys.path.insert(0, '$SRC'); import nearfield_data_v3 as n; n.build_rir_bank_v3('/content/data/rir_train_v3.npz', n_near=500, n_med=2000, n_far=3000, seed=101, real_rir_dirs=['$SLR28_DIR'])"
  cp /content/data/rir_train_v3.npz "$DRIVE/data/rir_train_v3.npz"
else
  cp "$DRIVE/data/rir_train_v3.npz" /content/data/rir_train_v3.npz
fi

if [ ! -f "$DRIVE/data/rir_valid_v3.npz" ]; then
  python -c "import sys; sys.path.insert(0, '$SRC'); import nearfield_data_v3 as n; n.build_rir_bank_v3('/content/data/rir_valid_v3.npz', n_near=80, n_med=200, n_far=300, seed=202)"
  cp /content/data/rir_valid_v3.npz "$DRIVE/data/rir_valid_v3.npz"
else
  cp "$DRIVE/data/rir_valid_v3.npz" /content/data/rir_valid_v3.npz
fi

echo "setup v3 complete"
