"""v2 超短窗（0.16-1.00s）跨句师生蒸馏 + 难负例压制微调脚本。

支持两种完全商用许可的互补架构：
1. ReDimNet2-B3（MIT 许可）：由冻结的 ReDimNet2-B6-LM 强教师（0.26% Vox1-O EER，MIT 许可）蒸馏，
   学生与教师同为 192 维嵌入空间，直接对齐更锐利的 B6 长窗说话人流形。
2. ERes2NetV2（3D-Speaker，Apache-2.0 许可）：由冻结的 ERes2NetV2 长窗教师自蒸馏，
   针对 0.16-0.45s 超短窗消除时长漂移与音素方差。

核心损失（全零测试集泄露，仅用商用语料 AISHELL-3 / VCTK / LibriTTS-R 等）：
- loss_cos: 跨句短窗 -> 教师长窗原型余弦距离 (1 - cos(s, p_y))
- loss_ce:  全说话人库 CosFace 大间隔分类（margin=0.22, scale=28）
- loss_hn:  显式 Top-K 难负例余弦压制，将最相似的 K 个异说话人压至 <= m_neg，
            直接降低 0.20-0.30s 下的异人极值（oth_max），服务 0 误放行目标。
"""
from __future__ import annotations

import argparse
import os
import random
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.utils.data import Dataset, DataLoader

SR = 16000


def collect_speakers(roots):
    spk_files = {}
    for root, tag in roots:
        if not os.path.exists(root):
            continue
        for ext in ("*.flac", "*.wav"):
            for p in Path(root).rglob(ext):
                if tag == "librittsr":
                    spk = f"{tag}_{p.parent.parent.name}"
                else:
                    spk = f"{tag}_{p.parent.name}"
                spk_files.setdefault(spk, []).append(str(p))
    return {k: sorted(v) for k, v in spk_files.items() if len(v) >= 4}


def load_voiced(path: str, thr_db: float = -38.0) -> np.ndarray:
    """加载 16k 音频并仅保留有效发声帧（与流式门控 _voiced 口径一致）。"""
    try:
        x, r = sf.read(path, dtype="float32", always_2d=True)
    except Exception:
        return np.zeros(0, np.float32)
    x = x.mean(1)
    if r != SR or len(x) < int(0.35 * SR):
        return np.zeros(0, np.float32)
    x = x / (np.abs(x).max() + 1e-9) * 0.5
    win = SR // 100  # 10 ms
    n = len(x) // win
    if n == 0:
        return np.zeros(0, np.float32)
    frames = x[: n * win].reshape(n, win)
    db = 10.0 * np.log10(np.mean(frames ** 2, axis=1) + 1e-12)
    voiced = frames[db > thr_db].reshape(-1)
    return voiced.astype(np.float32)


def spectral_tilt(w: np.ndarray, db_per_oct: float) -> np.ndarray:
    """轻量频谱倾斜增强（模拟近场麦克风/前级降噪轻微频响染色，不改变声道共振峰）。"""
    n = len(w)
    spec = np.fft.rfft(w)
    freqs = np.fft.rfftfreq(n, d=1.0 / SR)
    octaves = np.log2(np.maximum(freqs, 100.0) / 1000.0)
    gain = 10.0 ** (np.clip(octaves * db_per_oct, -6.0, 6.0) / 20.0)
    y = np.fft.irfft(spec * gain, n=n).astype(np.float32)
    return y


def extract_fbank_batch(wav: torch.Tensor) -> torch.Tensor:
    """批量提取 80 维 Kaldi FBank + CMVN（兼容 3D-Speaker ERes2NetV2）。"""
    from torchaudio.compliance.kaldi import fbank
    feats = []
    wav_cpu = wav.detach().cpu()
    for i in range(wav_cpu.size(0)):
        f = fbank(wav_cpu[i : i + 1], num_mel_bins=80, sample_frequency=SR, dither=0.0)
        f = f - f.mean(dim=0, keepdim=True)
        feats.append(f)
    return torch.stack(feats, dim=0).to(wav.device)


def precompute_teacher_embs(teacher_fn, spk_files: dict) -> dict:
    """为每位商用说话人计算长窗教师原型向量（每说话人取最多 10 条 1.0-4.0s 有效语音）。"""
    t_embs = {}
    rng = random.Random(2026)
    with torch.no_grad():
        for i, (spk, flist) in enumerate(sorted(spk_files.items())):
            sample_f = list(flist)
            rng.shuffle(sample_f)
            embs = []
            for f in sample_f[:10]:
                w = load_voiced(f)
                if len(w) < int(0.8 * SR):
                    continue
                w = w[: 4 * SR]
                e = teacher_fn(w)
                embs.append(e)
            if embs:
                m = np.mean(embs, axis=0)
                t_embs[spk] = (m / (np.linalg.norm(m) + 1e-9)).astype(np.float32)
            if (i + 1) % 100 == 0:
                print(f"[teacher] {i+1}/{len(spk_files)} speakers cached", flush=True)
    return t_embs


class MultiDurationShortDataset(Dataset):
    """采出最长 1.00s（16000 样本）的有效发声片段，训练循环按 batch 动态裁成 0.16..1.00s。"""

    def __init__(self, spk_files: dict, t_embs: dict, max_samples: int = 16000, steps_per_epoch: int = 200, batch_size: int = 64):
        self.spks = sorted(t_embs.keys())
        self.spk_files = spk_files
        self.t_embs = t_embs
        self.max_samples = max_samples
        self.length = steps_per_epoch * batch_size

    def __len__(self):
        return self.length

    def __getitem__(self, idx):
        spk = self.spks[idx % len(self.spks)]
        flist = self.spk_files[spk]
        w = np.zeros(self.max_samples, np.float32)
        for _ in range(12):
            cand = load_voiced(random.choice(flist))
            if len(cand) >= 4800:
                if len(cand) >= self.max_samples:
                    # 50% 从有效起音开始（直接针对 <=0.30s 开口放行），50% 随机截取
                    if random.random() < 0.50:
                        p0 = random.randint(0, min(len(cand) - self.max_samples, int(0.08 * SR)))
                    else:
                        p0 = random.randint(0, len(cand) - self.max_samples)
                    w = cand[p0 : p0 + self.max_samples].copy()
                else:
                    # 长度在 0.30..1.00s 之间：优先保留起音，尾部循环填充仅在短窗裁切外
                    reps = (self.max_samples + len(cand) - 1) // len(cand)
                    w = np.tile(cand, reps)[: self.max_samples].copy()
                break
        # 随机增益（覆盖 0.3x..1.5x）
        gain = 10.0 ** (random.uniform(-14.0, 4.0) / 20.0)
        w = w * gain
        # 30% 轻微频谱倾斜（抗近场模型频响微差）
        if random.random() < 0.30:
            w = spectral_tilt(w, random.uniform(-1.5, 1.5))
        # 30% 轻度加性底噪（18..36 dB SNR）
        if random.random() < 0.30:
            snr = random.uniform(18.0, 36.0)
            sig_rms = float(np.sqrt(np.mean(w ** 2) + 1e-12))
            w = w + np.random.randn(len(w)).astype(np.float32) * (sig_rms * (10.0 ** (-snr / 20.0)))
        w = np.clip(w, -0.98, 0.98).astype(np.float32)
        return torch.from_numpy(w), torch.from_numpy(self.t_embs[spk]), self.spks.index(spk)


def hard_neg_loss(logits: torch.Tensor, spk_id: torch.Tensor, topk: int = 12, margin_neg: float = 0.18) -> torch.Tensor:
    """将每条样本最相似的 Top-K 异说话人余弦相似度显式压低至 margin_neg 以下。"""
    mask = F.one_hot(spk_id, num_classes=logits.size(1)).bool()
    neg_logits = logits.masked_fill(mask, -2.0)
    top_vals, _ = torch.topk(neg_logits, k=min(topk, logits.size(1) - 1), dim=-1)
    return F.relu(top_vals - margin_neg).pow(2).mean()


def train_redimnet2(a, spk_files, device):
    sys.path.insert(0, a.rd_dir)
    from redimnet2 import ReDimNet2Wrap

    b6_pt = os.path.join(a.rd_dir, "b6-vb2+vox2+cnc2_v0-lm.pt")
    if not os.path.exists(b6_pt):
        subprocess.run(
            ["curl", "-sSL", "-o", b6_pt, "https://github.com/PalabraAI/redimnet2/releases/download/v1.0.0/b6-vb2+vox2+cnc2_v0-lm.pt"],
            check=True,
        )
    ptn_pt = os.path.join(a.rd_dir, "b3-vb2+vox2+cnc2_v0-ptn.pt")
    if not os.path.exists(ptn_pt):
        subprocess.run(
            ["curl", "-sSL", "-o", ptn_pt, "https://github.com/PalabraAI/redimnet2/releases/download/v1.0.0/b3-vb2+vox2+cnc2_v0-ptn.pt"],
            check=True,
        )

    ckpt_t = torch.load(b6_pt, map_location=device)
    teacher = ReDimNet2Wrap(**ckpt_t["model_config"]).to(device)
    teacher.load_state_dict(ckpt_t["state_dict"])
    teacher.eval()
    for p in teacher.parameters():
        p.requires_grad_(False)

    ckpt_s = torch.load(ptn_pt, map_location=device)
    student = ReDimNet2Wrap(**ckpt_s["model_config"]).to(device)
    student.load_state_dict(ckpt_s["state_dict"])

    def t_fn(w: np.ndarray) -> np.ndarray:
        e = teacher(torch.from_numpy(w[None]).to(device))[0]
        return F.normalize(e, dim=-1).cpu().numpy()

    t_embs = precompute_teacher_embs(t_fn, spk_files)
    spks_sorted = sorted(t_embs.keys())
    proto_mat = torch.from_numpy(np.stack([t_embs[s] for s in spks_sorted])).to(device)

    ds = MultiDurationShortDataset(spk_files, t_embs, max_samples=16000, steps_per_epoch=a.steps_per_epoch, batch_size=a.batch_size)
    dl = DataLoader(ds, batch_size=a.batch_size, shuffle=True, num_workers=2, drop_last=True)

    opt = torch.optim.AdamW(student.parameters(), lr=a.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=a.epochs, eta_min=1e-6)
    scaler = torch.amp.GradScaler("cuda")

    # 重点覆盖 0.18-0.30s，同时保留 0.45s / 0.80s 保证长窗无缝衔接
    crop_choices = [2880, 3200, 3840, 4480, 4800, 4800, 7200, 12800]

    for ep in range(1, a.epochs + 1):
        student.train()
        t0 = time.perf_counter()
        tot_cos = tot_ce = tot_hn = 0.0
        n_b = 0
        for wav, t_emb, spk_id in dl:
            crop_n = random.choice(crop_choices)
            wav = wav[:, :crop_n].to(device, non_blocking=True)
            t_emb = t_emb.to(device, non_blocking=True)
            spk_id = spk_id.to(device, non_blocking=True)

            opt.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda"):
                s_emb = F.normalize(student(wav), dim=-1)
                loss_cos = (1.0 - (s_emb * t_emb).sum(dim=-1)).mean()
                logits = s_emb @ proto_mat.T
                one_hot = F.one_hot(spk_id, num_classes=proto_mat.size(0)).to(logits.dtype)
                loss_ce = F.cross_entropy((logits - 0.22 * one_hot) * 28.0, spk_id)
                loss_hn = hard_neg_loss(logits, spk_id, topk=12, margin_neg=0.18)
                loss = loss_cos + 0.25 * loss_ce + 3.0 * loss_hn

            scaler.scale(loss).backward()
            scaler.unscale_(opt)
            torch.nn.utils.clip_grad_norm_(student.parameters(), 3.0)
            scaler.step(opt)
            scaler.update()

            tot_cos += float(loss_cos.item())
            tot_ce += float(loss_ce.item())
            tot_hn += float(loss_hn.item())
            n_b += 1
        sched.step()
        print(
            f"[rd2_b3<-b6] Ep {ep:02d}/{a.epochs} ({time.perf_counter()-t0:.1f}s) "
            f"cos={tot_cos/n_b:.4f} ce={tot_ce/n_b:.4f} hn={tot_hn/n_b:.5f} lr={sched.get_last_lr()[0]:.2e}",
            flush=True,
        )

    pt_out = os.path.join(a.out_dir, "redimnet2_b3_from_b6_v2.pt")
    torch.save({"model_config": ckpt_s["model_config"], "state_dict": student.cpu().state_dict()}, pt_out)

    import onnx
    onnx_out = os.path.join(a.out_dir, "redimnet2_b3_from_b6_v2_ir9.onnx")
    student.eval()
    torch.onnx.export(
        student,
        torch.randn(1, 4800),
        onnx_out,
        input_names=["input_values"],
        output_names=["embedding"],
        dynamic_axes={"input_values": {1: "num_samples"}},
        opset_version=17,
        dynamo=False,
    )
    m = onnx.load(onnx_out)
    if m.ir_version > 9:
        m.ir_version = 9
        onnx.save(m, onnx_out)
    print("Exported ReDimNet2-B3 v2 ONNX:", onnx_out, flush=True)


def train_eres2netv2(a, spk_files, device):
    """微调 3D-Speaker ERes2NetV2（Apache-2.0），自蒸馏长窗教师 + 难负例压制。"""
    sp3d = a.speaker3d_dir
    if not os.path.exists(sp3d):
        subprocess.run(["git", "clone", "--depth", "1", "https://github.com/modelscope/3D-Speaker.git", sp3d], check=True)
    sys.path.insert(0, sp3d)
    from speakerlab.models.eres2net.ERes2NetV2 import ERes2NetV2

    ckpt_path = os.path.join(sp3d, "pretrained_eres2netv2.ckpt")
    if not os.path.exists(ckpt_path):
        # 官方 ModelScope Apache-2.0 权重
        url = "https://www.modelscope.cn/models/iic/speech_eres2netv2_sv_zh-cn_16k-common/resolve/master/pretrained_eres2netv2.ckpt"
        subprocess.run(["curl", "-sSL", "-o", ckpt_path, url], check=True)

    state = torch.load(ckpt_path, map_location="cpu")
    teacher = ERes2NetV2(feat_dim=80, embedding_size=192, baseWidth=26, scale=2, expansion=2).to(device)
    teacher.load_state_dict(state, strict=True)
    teacher.eval()
    for p in teacher.parameters():
        p.requires_grad_(False)

    student = ERes2NetV2(feat_dim=80, embedding_size=192, baseWidth=26, scale=2, expansion=2).to(device)
    student.load_state_dict(state, strict=True)

    def t_fn(w: np.ndarray) -> np.ndarray:
        fb = extract_fbank_batch(torch.from_numpy(w[None]).to(device))
        e = teacher(fb)[0]
        return F.normalize(e, dim=-1).cpu().numpy()

    t_embs = precompute_teacher_embs(t_fn, spk_files)
    spks_sorted = sorted(t_embs.keys())
    proto_mat = torch.from_numpy(np.stack([t_embs[s] for s in spks_sorted])).to(device)

    ds = MultiDurationShortDataset(spk_files, t_embs, max_samples=16000, steps_per_epoch=a.steps_per_epoch, batch_size=a.batch_size)
    dl = DataLoader(ds, batch_size=a.batch_size, shuffle=True, num_workers=2, drop_last=True)

    opt = torch.optim.AdamW(student.parameters(), lr=a.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=a.epochs, eta_min=1e-6)
    scaler = torch.amp.GradScaler("cuda")

    crop_choices = [2880, 3200, 3840, 4480, 4800, 4800, 7200, 12800]

    for ep in range(1, a.epochs + 1):
        student.train()
        t0 = time.perf_counter()
        tot_cos = tot_ce = tot_hn = 0.0
        n_b = 0
        for wav, t_emb, spk_id in dl:
            crop_n = random.choice(crop_choices)
            fb = extract_fbank_batch(wav[:, :crop_n]).to(device, non_blocking=True)
            t_emb = t_emb.to(device, non_blocking=True)
            spk_id = spk_id.to(device, non_blocking=True)

            opt.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", dtype=torch.bfloat16):
                s_emb = F.normalize(student(fb).float(), dim=-1)
                loss_cos = (1.0 - (s_emb * t_emb).sum(dim=-1)).mean()
                logits = s_emb @ proto_mat.T
                one_hot = F.one_hot(spk_id, num_classes=proto_mat.size(0)).to(logits.dtype)
                loss_ce = F.cross_entropy((logits - 0.22 * one_hot) * 28.0, spk_id)
                loss_hn = hard_neg_loss(logits, spk_id, topk=12, margin_neg=0.18)
                loss = loss_cos + 0.25 * loss_ce + 3.0 * loss_hn

            loss.backward()
            torch.nn.utils.clip_grad_norm_(student.parameters(), 3.0)
            opt.step()

            tot_cos += float(loss_cos.item())
            tot_ce += float(loss_ce.item())
            tot_hn += float(loss_hn.item())
            n_b += 1
        sched.step()
        print(
            f"[er2v2] Ep {ep:02d}/{a.epochs} ({time.perf_counter()-t0:.1f}s) "
            f"cos={tot_cos/n_b:.4f} ce={tot_ce/n_b:.4f} hn={tot_hn/n_b:.5f} lr={sched.get_last_lr()[0]:.2e}",
            flush=True,
        )

    pt_out = os.path.join(a.out_dir, "eres2netv2_short300_v2.ckpt")
    torch.save(student.cpu().state_dict(), pt_out)

    import onnx
    onnx_out = os.path.join(a.out_dir, "eres2netv2_short300_v2_ir9.onnx")
    student.eval()
    torch.onnx.export(
        student,
        torch.randn(1, 30, 80),
        onnx_out,
        input_names=["fbank"],
        output_names=["embedding"],
        dynamic_axes={"fbank": {1: "num_frames"}},
        opset_version=17,
        dynamo=False,
    )
    m = onnx.load(onnx_out)
    if m.ir_version > 9:
        m.ir_version = 9
        onnx.save(m, onnx_out)
    print("Exported ERes2NetV2 v2 ONNX:", onnx_out, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arch", choices=["redimnet2", "eres2netv2", "both"], default="both")
    ap.add_argument("--rd-dir", default="/content/work/redimnet2")
    ap.add_argument("--speaker3d-dir", default="/content/work/3D-Speaker")
    ap.add_argument("--out-dir", default="/content/drive/MyDrive/nearfield/sv_short_v2")
    ap.add_argument("--epochs", type=int, default=20)
    ap.add_argument("--steps-per-epoch", type=int, default=180)
    ap.add_argument("--batch-size", type=int, default=64)
    ap.add_argument("--lr", type=float, default=1.2e-4)
    a = ap.parse_args()

    os.makedirs(a.out_dir, exist_ok=True)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    spk_files = collect_speakers([
        ("/content/data/aishell3", "aishell3"),
        ("/content/data/vctk", "vctk"),
        ("/content/data/librittsr", "librittsr"),
        ("/content/data/librittsr360", "librittsr"),
    ])
    print(f"[short_sv_v2] {len(spk_files)} commercial speakers", flush=True)

    if a.arch in ("redimnet2", "both"):
        train_redimnet2(a, spk_files, device)
    if a.arch in ("eres2netv2", "both"):
        train_eres2netv2(a, spk_files, device)


if __name__ == "__main__":
    main()
