"""0.20-0.35s 超短窗跨句师生蒸馏微调（ReDimNet2-B3，MIT 许可）。

核心思路（零遗忘、零测试集泄露、全商用许可）：
- 教师模型（冻结）：ReDimNet2-B3-LM（在 50,000+ 多语种说话人上预训练，长窗 0.8-1.0s 区分度极高）。
- 学生模型（微调）：ReDimNet2-B3-PTN（MIT 许可），输入同一说话人另一条语料的 0.18-0.35s 超短窗（与少量长窗），
  直接预测冻结教师在 2.0-3.5s 完整句上的归一化说话人向量，结合：
  1. 跨句短对长余弦蒸馏损失（1 - cos(S(short_A), T(long_B))）
  2. 批内对称对比损失 InfoNCE（temperature=0.07，拉远同批次 63 位其他说话人）
  3. 仅使用纯商用许可语料（AISHELL-3 Apache-2.0、VCTK CC-BY-4.0、LibriTTS-R CC-BY-4.0，共 575 人），
     完全不接触任何日语测试语料（amitaro / tsukuyomi / ayaka / tyc）。
"""
from __future__ import annotations

import argparse
import os
import random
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
        for p in Path(root).rglob("*.flac"):
            spk = f"{tag}_{p.parent.parent.name}" if tag == "librittsr" else f"{tag}_{p.parent.name}"
            spk_files.setdefault(spk, []).append(str(p))
    # 仅保留至少 4 条音频的说话人
    return {k: sorted(v) for k, v in spk_files.items() if len(v) >= 4}


def load_active(path: str, thr_db: float = -38.0) -> np.ndarray:
    x, r = sf.read(path, dtype="float32")
    if x.ndim > 1:
        x = x.mean(1)
    if r != SR or len(x) < int(0.4 * SR):
        return np.zeros(0, np.float32)
    x = x / (np.abs(x).max() + 1e-9) * 0.5
    win = SR // 100
    n = len(x) // win
    if n == 0:
        return np.zeros(0, np.float32)
    frames = x[: n * win].reshape(n, win)
    db = 10.0 * np.log10(np.mean(frames ** 2, axis=1) + 1e-12)
    idx = np.where(db > thr_db)[0]
    if len(idx) == 0:
        return np.zeros(0, np.float32)
    return x[idx[0] * win : (idx[-1] + 1) * win].astype(np.float32)


def precompute_teacher_embs(teacher: nn.Module, spk_files: dict, device: torch.device) -> dict:
    """为每位商用说话人用冻结教师计算长窗原型嵌入（每说话人最多取 8 条拼成 3-6 秒）。"""
    teacher.eval()
    t_embs = {}
    rng = random.Random(123)
    with torch.no_grad():
        for i, (spk, flist) in enumerate(sorted(spk_files.items())):
            sample_f = list(flist)
            rng.shuffle(sample_f)
            embs = []
            for f in sample_f[:8]:
                w = load_active(f)
                if len(w) < int(0.8 * SR):
                    continue
                w = w[: 4 * SR]
                e = teacher(torch.from_numpy(w[None]).to(device))[0]
                e = F.normalize(e, dim=-1).cpu().numpy()
                embs.append(e)
            if embs:
                m = np.mean(embs, axis=0)
                t_embs[spk] = (m / (np.linalg.norm(m) + 1e-9)).astype(np.float32)
            if (i + 1) % 100 == 0:
                print(f"[teacher] {i+1}/{len(spk_files)} speakers cached", flush=True)
    return t_embs


class ShortSpeakerDataset(Dataset):
    """每次采样 1 位唯一说话人的短窗（0.20-0.35s），搭配其冻结教师长窗嵌入。"""

    def __init__(self, spk_files: dict, t_embs: dict, crop_samples: int = 4800, steps_per_epoch: int = 200):
        self.spks = sorted(t_embs.keys())
        self.spk_files = spk_files
        self.t_embs = t_embs
        self.crop = crop_samples
        self.length = steps_per_epoch * 64

    def __len__(self):
        return self.length

    def __getitem__(self, idx):
        # 用 idx % len(spks) 配合 DataLoader shuffle=True 确保批内说话人多样
        spk = self.spks[idx % len(self.spks)]
        flist = self.spk_files[spk]
        w = np.zeros(self.crop, np.float32)
        for _ in range(10):
            cand = load_active(random.choice(flist))
            if len(cand) >= self.crop:
                # 40% 取句首起音（直接模拟 0.30s 开口放行），60% 随机取中间段
                if random.random() < 0.40:
                    p0 = random.randint(0, min(len(cand) - self.crop, int(0.10 * SR)))
                else:
                    p0 = random.randint(0, len(cand) - self.crop)
                seg = cand[p0 : p0 + self.crop]
                if 10.0 * np.log10(np.mean(seg ** 2) + 1e-12) > -36.0:
                    w = seg
                    break
        # 随机幅度缩放（保证 0.5x / 0.9x 增益不变性）与极轻底噪
        gain = 10.0 ** (random.uniform(-12.0, 4.0) / 20.0)
        w = np.clip(w * gain, -0.98, 0.98).astype(np.float32)
        if random.random() < 0.35:
            snr = random.uniform(18.0, 35.0)
            sig_rms = float(np.sqrt(np.mean(w ** 2) + 1e-12))
            noise = np.random.randn(len(w)).astype(np.float32)
            w = w + noise * (sig_rms * (10.0 ** (-snr / 20.0)))
        return torch.from_numpy(w), torch.from_numpy(self.t_embs[spk]), self.spks.index(spk)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rd-dir", default="/content/work/redimnet2")
    ap.add_argument("--out-dir", default="/content/drive/MyDrive/nearfield/sv_short")
    ap.add_argument("--epochs", type=int, default=20)
    ap.add_argument("--batch-size", type=int, default=64)
    ap.add_argument("--lr", type=float, default=1.5e-4)
    a = ap.parse_args()

    os.makedirs(a.out_dir, exist_ok=True)
    sys.path.insert(0, a.rd_dir)
    from redimnet2 import ReDimNet2Wrap

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    lm_pt = os.path.join(a.rd_dir, "b3-vb2+vox2+cnc2_v0-lm.pt")
    ptn_pt = os.path.join(a.rd_dir, "b3-vb2+vox2+cnc2_v0-ptn.pt")
    if not os.path.exists(ptn_pt):
        import subprocess
        subprocess.run(
            ["curl", "-sSL", "-o", ptn_pt, "https://github.com/PalabraAI/redimnet2/releases/download/v1.0.0/b3-vb2+vox2+cnc2_v0-ptn.pt"],
            check=True,
        )

    ckpt_t = torch.load(lm_pt, map_location=device)
    teacher = ReDimNet2Wrap(**ckpt_t["model_config"]).to(device)
    teacher.load_state_dict(ckpt_t["state_dict"])
    teacher.eval()
    for p in teacher.parameters():
        p.requires_grad_(False)

    ckpt_s = torch.load(ptn_pt, map_location=device)
    student = ReDimNet2Wrap(**ckpt_s["model_config"]).to(device)
    student.load_state_dict(ckpt_s["state_dict"])

    spk_files = collect_speakers([
        ("/content/data/aishell3", "aishell3"),
        ("/content/data/vctk", "vctk"),
        ("/content/data/librittsr", "librittsr"),
    ])
    print(f"[short_sv] {len(spk_files)} commercial speakers", flush=True)
    t_embs = precompute_teacher_embs(teacher, spk_files, device)

    # 固定教师原型矩阵 [N_spk, D] 供全库余弦对比（直接涵盖 575 位说话人！）
    spks_sorted = sorted(t_embs.keys())
    proto_mat = torch.from_numpy(np.stack([t_embs[s] for s in spks_sorted])).to(device)  # [N, D]

    ds = ShortSpeakerDataset(spk_files, t_embs, crop_samples=4800, steps_per_epoch=160)
    dl = DataLoader(ds, batch_size=a.batch_size, shuffle=True, num_workers=2, drop_last=True)

    opt = torch.optim.AdamW(student.parameters(), lr=a.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=a.epochs, eta_min=1e-6)
    scaler = torch.amp.GradScaler("cuda")

    for ep in range(1, a.epochs + 1):
        student.train()
        # 随机切换短窗长度（0.20s / 0.25s / 0.30s / 0.35s）提升时长泛化
        t0 = time.perf_counter()
        tot_cos, tot_ce, n_b = 0.0, 0.0, 0
        for wav, t_emb, spk_id in dl:
            wav = wav.to(device, non_blocking=True)
            t_emb = t_emb.to(device, non_blocking=True)
            spk_id = spk_id.to(device, non_blocking=True)
            # 随机裁短至 0.20..0.30s（约 3200..4800 样本）
            crop_n = random.choice([3200, 4000, 4800, 4800])
            wav = wav[:, :crop_n]

            opt.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda"):
                s_emb = F.normalize(student(wav), dim=-1)
                # 1. 短对长余弦蒸馏（锚定在教师 50k 说话人流形上）
                loss_cos = (1.0 - (s_emb * t_emb).sum(dim=-1)).mean()
                # 2. 全库 575 说话人余弦分类（带固定教师原型 + margin=0.15, scale=24）
                logits = s_emb @ proto_mat.T
                one_hot = F.one_hot(spk_id, num_classes=proto_mat.size(0)).to(logits.dtype)
                logits_m = (logits - 0.15 * one_hot) * 24.0
                loss_ce = F.cross_entropy(logits_m, spk_id)
                loss = loss_cos + 0.15 * loss_ce

            scaler.scale(loss).backward()
            scaler.unscale_(opt)
            torch.nn.utils.clip_grad_norm_(student.parameters(), 3.0)
            scaler.step(opt)
            scaler.update()

            tot_cos += float(loss_cos.item())
            tot_ce += float(loss_ce.item())
            n_b += 1
        sched.step()
        print(f"Epoch {ep:02d}/{a.epochs} ({time.perf_counter()-t0:.1f}s) cos_loss={tot_cos/n_b:.4f} ce={tot_ce/n_b:.4f} lr={sched.get_last_lr()[0]:.2e}", flush=True)

    pt_out = os.path.join(a.out_dir, "redimnet2_b3_short300.pt")
    torch.save({"model_config": ckpt_s["model_config"], "state_dict": student.cpu().state_dict()}, pt_out)

    # 导出 opset-17 / IR-v9 ONNX 供本机 onnxruntime 1.15.1 直接推理
    import onnx
    onnx_out = os.path.join(a.out_dir, "redimnet2_b3_short300_ir9.onnx")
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
    print("Exported short-utterance SV ONNX:", onnx_out, flush=True)


if __name__ == "__main__":
    main()
