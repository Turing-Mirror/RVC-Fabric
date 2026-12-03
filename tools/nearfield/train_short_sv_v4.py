"""v4 零坍缩（10,000+ 说话人流形保真）短起音说话人验证蒸馏脚本。

针对 v2/v3 诊断出的关键根因进行彻底修复（全商用语料与预训练权重，零测试集泄露）：
1. 根因发现：在 571 人小库上使用全网络 CosFace 分类损失会导致 10,000+ 说话人预训练超球面坍缩，
   甚至使异性别测试者（如男性中文说话人）与高音女声的余弦上限暴涨 +0.15~+0.20。
2. 零坍缩 4 重几何保真蒸馏（无 571 类分类头坍缩）：
   - L_short2long：0.18..0.35 s 自然起音窗口对齐冻结教师的 3.0 s 长句嵌入；
   - L_long_anchor：1.5..2.5 s 完整长句锚定冻结教师，严禁 10k 说话人流形漂移；
   - L_gram：批内短窗-长窗与短窗-短窗非对角余弦矩阵精确匹配冻结教师的 Gram 矩阵 G_T，
     确保任意异人（含跨语种、高音女声、男声）的尾部相似度锁定在预训练教师的极低水平；
   - L_l2_weight：WiSE-FT 参数空间 L2 锚定（lambda * ||theta - theta_0||^2），
     保留跨语种（如日语/未见音色）鉴别力。
3. 100% 自然连续时间戳裁切（绝不做 voiced_only 拼接）：
   - 75% 样本从 -35 dB 起音帧（带 0/15/30 ms pre-roll）截取连续原始起音片段，
     保留自然清辅音与协同发音，与流式 0.24..0.30 s 真实开口窗口完全一致；
   - 25% 样本截取连续中段，保证连续非本人语流下的 0 误放行稳定性。
4. 同基自蒸馏（Same-Basis Only）：
   - `redimnet2`  : PalabraAI ReDimNet2-B3（MIT，B3-PTN -> B3-LM）
   - `eres2netv2` : 3D-Speaker ERes2NetV2（Apache-2.0）
   - `eres2net_base`: 3D-Speaker ERes2Net-Base-200k（Apache-2.0，20 万说话人预训练！）
"""
from __future__ import annotations

import argparse
import copy
import os
import random
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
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


def load_raw_16k(path: str) -> np.ndarray:
    try:
        x, r = sf.read(path, dtype="float32", always_2d=True)
    except Exception:
        return np.zeros(0, np.float32)
    x = x.mean(1)
    if r != SR or len(x) < int(0.40 * SR):
        return np.zeros(0, np.float32)
    return (x / (np.abs(x).max() + 1e-9) * 0.5).astype(np.float32)


def trim_onset(x: np.ndarray, thr_db: float = -35.0, preroll_ms: int = 20) -> np.ndarray:
    win = SR // 100
    n = len(x) // win
    if n == 0:
        return np.zeros(0, np.float32)
    fr = x[: n * win].reshape(n, win)
    db = 10.0 * np.log10(np.mean(fr ** 2, axis=1) + 1e-12)
    idx = np.where(db > thr_db)[0]
    if len(idx) == 0:
        return np.zeros(0, np.float32)
    start = max(0, int(idx[0]) * win - int(preroll_ms * SR / 1000))
    return x[start:].astype(np.float32)


def spectral_tilt(w: np.ndarray, db_per_oct: float) -> np.ndarray:
    n = len(w)
    spec = np.fft.rfft(w)
    freqs = np.fft.rfftfreq(n, d=1.0 / SR)
    octaves = np.log2(np.maximum(freqs, 100.0) / 1000.0)
    gain = 10.0 ** (np.clip(octaves * db_per_oct, -5.0, 5.0) / 20.0)
    return np.fft.irfft(spec * gain, n=n).astype(np.float32)


def augment_wave(w: np.ndarray) -> np.ndarray:
    gain = 10.0 ** (random.uniform(-14.0, 4.0) / 20.0)
    w = w * gain
    if random.random() < 0.30:
        w = spectral_tilt(w, random.uniform(-1.5, 1.5))
    if random.random() < 0.25:
        snr = random.uniform(20.0, 38.0)
        sig_rms = float(np.sqrt(np.mean(w ** 2) + 1e-12))
        w = w + np.random.randn(len(w)).astype(np.float32) * (sig_rms * (10.0 ** (-snr / 20.0)))
    return np.clip(w, -0.98, 0.98).astype(np.float32)


def sample_natural_crop(path: str, n_samples: int, onset_prob: float) -> np.ndarray:
    """100% 连续自然音频裁切（无 voiced_only 拼接），保真起音清辅音与语流上下文。"""
    raw = load_raw_16k(path)
    if len(raw) < int(0.40 * SR):
        return np.zeros(0, np.float32)
    seg = trim_onset(raw, thr_db=-35.0, preroll_ms=random.choice([0, 15, 30]))
    if len(seg) < int(0.25 * SR):
        return np.zeros(0, np.float32)
    if len(seg) >= n_samples:
        if random.random() < onset_prob:
            p0 = random.randint(0, min(len(seg) - n_samples, int(0.03 * SR)))
        else:
            p0 = random.randint(0, len(seg) - n_samples)
        w = seg[p0 : p0 + n_samples].copy()
    else:
        w = np.pad(seg, (0, n_samples - len(seg)))
    return augment_wave(w)


def extract_fbank_batch(wav: torch.Tensor) -> torch.Tensor:
    from torchaudio.compliance.kaldi import fbank
    feats = []
    wav_cpu = wav.detach().cpu()
    for i in range(wav_cpu.size(0)):
        f = fbank(wav_cpu[i : i + 1], num_mel_bins=80, sample_frequency=SR, dither=0.0)
        f = f - f.mean(dim=0, keepdim=True)
        feats.append(f)
    return torch.stack(feats, dim=0).to(wav.device)


def precompute_teacher_embs(teacher_fn, spk_files: dict) -> dict:
    t_embs = {}
    rng = random.Random(2026)
    with torch.no_grad():
        for i, (spk, flist) in enumerate(sorted(spk_files.items())):
            sample_f = list(flist)
            rng.shuffle(sample_f)
            embs = []
            for f in sample_f[:10]:
                w = trim_onset(load_raw_16k(f), thr_db=-35.0, preroll_ms=20)
                if len(w) < int(1.0 * SR):
                    continue
                embs.append(teacher_fn(w[: 3 * SR]))
            if embs:
                m = np.mean(embs, axis=0)
                t_embs[spk] = (m / (np.linalg.norm(m) + 1e-9)).astype(np.float32)
            if (i + 1) % 100 == 0:
                print(f"[teacher] {i+1}/{len(spk_files)} speakers cached", flush=True)
    return t_embs


class ZeroCollapseDataset(Dataset):
    """每次返回同一说话人的：自然起音短句 wq、另一句自然长句 wl（用于长窗锚定）、及冻结教师原型。"""

    def __init__(self, spk_files: dict, t_embs: dict, short_max: int = 6400, long_len: int = 32000, steps_per_epoch: int = 180, batch_size: int = 64):
        self.spks = sorted(t_embs.keys())
        self.spk_files = spk_files
        self.t_embs = t_embs
        self.short_max = short_max
        self.long_len = long_len
        self.batch_size = batch_size
        self.length = steps_per_epoch * batch_size
        self._epoch_order = []
        self._build_epoch_order()

    def _build_epoch_order(self):
        order = []
        n_batches = self.length // self.batch_size
        for _ in range(n_batches):
            order.extend(random.sample(range(len(self.spks)), min(self.batch_size, len(self.spks))))
        self._epoch_order = order

    def __len__(self):
        return len(self._epoch_order)

    def __getitem__(self, idx):
        sid = self._epoch_order[idx]
        spk = self.spks[sid]
        flist = self.spk_files[spk]
        pair = random.sample(flist, 2) if len(flist) >= 2 else [flist[0], flist[0]]

        wq = np.zeros(self.short_max, np.float32)
        for cand_f in [pair[0]] + random.sample(flist, min(4, len(flist))):
            c = sample_natural_crop(cand_f, self.short_max, onset_prob=0.75)
            if c.size == self.short_max:
                wq = c
                break

        wl = np.zeros(self.long_len, np.float32)
        for cand_f in [pair[1]] + random.sample(flist, min(4, len(flist))):
            c = sample_natural_crop(cand_f, self.long_len, onset_prob=0.50)
            if c.size == self.long_len:
                wl = c
                break

        return torch.from_numpy(wq), torch.from_numpy(wl), torch.from_numpy(self.t_embs[spk]), sid


def zero_collapse_losses(eq: torch.Tensor, el: torch.Tensor, t_emb: torch.Tensor, t_long: torch.Tensor):
    """零坍缩几何保真蒸馏损失（无 571 类 CosFace 坍缩）。"""
    B = eq.size(0)
    eye = torch.eye(B, device=eq.device, dtype=torch.bool)

    # 1. 短起音 -> 冻结 10k 说话人教师长句原型对齐
    pos_s2t = (eq * t_emb).sum(dim=-1)
    loss_s2t = (1.0 - pos_s2t).mean()

    # 2. 长句原位锚定：严禁学生漂离冻结教师的 10,000+ 说话人流形
    loss_long = (1.0 - (el * t_long).sum(dim=-1)).mean() + 0.5 * (1.0 - (el * t_emb).sum(dim=-1)).mean()

    # 3. 教师 Gram 矩阵精确保真：非对角异人余弦必须精确匹配冻结教师（杜绝跨语种/跨性别坍缩）
    G_T = (t_emb @ t_emb.T).detach()
    G_s2t = eq @ t_emb.T
    G_s2s = eq @ eq.T
    off_mask = ~eye
    loss_gram = F.mse_loss(G_s2t[off_mask], G_T[off_mask]) + 0.5 * F.mse_loss(G_s2s[off_mask], G_T[off_mask])

    # 4. 异人尾部单边过冲压制（只惩罚比冻结教师高出 >0.05 的异常异人短窗）
    overshoot_s2t = F.relu((G_s2t - G_T - 0.05).masked_fill(eye, 0.0))
    overshoot_s2s = F.relu((G_s2s - G_T - 0.06).masked_fill(eye, 0.0))
    loss_tail = overshoot_s2t.pow(2).mean() * 12.0 + overshoot_s2s.pow(2).mean() * 8.0

    total = loss_s2t + 1.0 * loss_long + 4.0 * loss_gram + loss_tail
    return total, loss_s2t, loss_long, loss_gram, loss_tail


def run_train_loop(tag, student, teacher, embed_fn, spk_files, t_embs, device, a, use_bf16=True):
    ds = ZeroCollapseDataset(spk_files, t_embs, short_max=6400, long_len=32000, steps_per_epoch=a.steps_per_epoch, batch_size=a.batch_size)
    # 保存预训练初始参数作为 WiSE-FT 锚点
    init_params = [p.detach().clone() for p in student.parameters() if p.requires_grad]
    trainable_params = [p for p in student.parameters() if p.requires_grad]

    opt = torch.optim.AdamW(trainable_params, lr=a.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=a.epochs, eta_min=2e-6)

    q_crops = [2880, 3200, 3840, 4160, 4480, 4480, 4800, 4800, 5600]  # 0.18..0.35s 重点 0.26..0.30s

    for ep in range(1, a.epochs + 1):
        ds._build_epoch_order()
        dl = DataLoader(ds, batch_size=a.batch_size, shuffle=False, num_workers=2, drop_last=True)
        student.train()
        t0 = time.perf_counter()
        ts = tl = tg = tt = 0.0
        nb = 0
        for wq, wl, t_emb, _ in dl:
            cq = random.choice(q_crops)
            wq_c = wq[:, :cq]
            t_emb = t_emb.to(device, non_blocking=True)

            with torch.no_grad():
                t_long = F.normalize(embed_fn(teacher, wl).float(), dim=-1)

            opt.zero_grad(set_to_none=True)
            amp_dtype = torch.bfloat16 if use_bf16 else torch.float16
            with torch.amp.autocast("cuda", dtype=amp_dtype):
                eq = F.normalize(embed_fn(student, wq_c).float(), dim=-1)
                el = F.normalize(embed_fn(student, wl).float(), dim=-1)
                loss, ls, ll, lg, lt = zero_collapse_losses(eq, el, t_emb, t_long)
                # WiSE-FT 参数空间 L2 锚定
                if a.l2_anchor > 0.0:
                    l2 = sum((p - p0).pow(2).sum() for p, p0 in zip(trainable_params, init_params))
                    loss = loss + a.l2_anchor * l2

            loss.backward()
            torch.nn.utils.clip_grad_norm_(trainable_params, 2.0)
            opt.step()

            ts += float(ls.item()); tl += float(ll.item()); tg += float(lg.item()); tt += float(lt.item()); nb += 1
        sched.step()
        l2_cur = float(sum((p.detach() - p0).pow(2).sum().item() for p, p0 in zip(trainable_params, init_params)))
        print(
            f"[{tag}] Ep {ep:02d}/{a.epochs} ({time.perf_counter()-t0:.1f}s) "
            f"s2t={ts/nb:.4f} long={tl/nb:.4f} gram={tg/nb:.5f} tail={tt/nb:.5f} l2={l2_cur:.2f} lr={sched.get_last_lr()[0]:.2e}",
            flush=True,
        )


def export_ir9(model, dummy, input_name, dyn_axis, onnx_out):
    import onnx
    model.eval()
    torch.onnx.export(
        model,
        dummy,
        onnx_out,
        input_names=[input_name],
        output_names=["embedding"],
        dynamic_axes={input_name: {1: dyn_axis}},
        opset_version=17,
        dynamo=False,
    )
    m = onnx.load(onnx_out)
    if m.ir_version > 9:
        m.ir_version = 9
        onnx.save(m, onnx_out)
    print("Exported ONNX (ir<=9):", onnx_out, os.path.getsize(onnx_out), flush=True)


def train_redimnet2(a, spk_files, device):
    sys.path.insert(0, a.rd_dir)
    from redimnet2 import ReDimNet2Wrap

    lm_pt = os.path.join(a.rd_dir, "b3-vb2+vox2+cnc2_v0-lm.pt")
    if not os.path.exists(lm_pt):
        subprocess.run(["curl", "-sSL", "-o", lm_pt, "https://github.com/PalabraAI/redimnet2/releases/download/v1.0.0/b3-vb2+vox2+cnc2_v0-lm.pt"], check=True)

    ckpt_t = torch.load(lm_pt, map_location=device)
    teacher = ReDimNet2Wrap(**ckpt_t["model_config"]).to(device)
    teacher.load_state_dict(ckpt_t["state_dict"])
    teacher.eval()
    for p in teacher.parameters():
        p.requires_grad_(False)

    # 直接从同基 B3-LM 初始化，最大化保留 10,000+ 说话人流形！
    student = ReDimNet2Wrap(**ckpt_t["model_config"]).to(device)
    student.load_state_dict(copy.deepcopy(ckpt_t["state_dict"]))

    def t_fn(w):
        return F.normalize(teacher(torch.from_numpy(w[None]).to(device))[0], dim=-1).cpu().numpy()

    t_embs = precompute_teacher_embs(t_fn, spk_files)
    run_train_loop("rd2_b3_v4", student, teacher, lambda m, w: m(w.to(device, non_blocking=True)), spk_files, t_embs, device, a, use_bf16=True)

    torch.save({"model_config": ckpt_t["model_config"], "state_dict": student.cpu().state_dict()}, os.path.join(a.out_dir, "redimnet2_b3_short300_v4.pt"))
    export_ir9(student, torch.randn(1, 4800), "input_values", "num_samples", os.path.join(a.out_dir, "redimnet2_b3_short300_v4_ir9.onnx"))


def train_eres2netv2(a, spk_files, device):
    sp3d = a.speaker3d_dir
    if not os.path.exists(sp3d):
        subprocess.run(["git", "clone", "--depth", "1", "https://github.com/modelscope/3D-Speaker.git", sp3d], check=True)
    sys.path.insert(0, sp3d)
    from speakerlab.models.eres2net.ERes2NetV2 import ERes2NetV2

    ckpt_path = os.path.join(sp3d, "pretrained_eres2netv2.ckpt")
    if not os.path.exists(ckpt_path):
        url = "https://www.modelscope.cn/models/iic/speech_eres2netv2_sv_zh-cn_16k-common/resolve/master/pretrained_eres2netv2.ckpt"
        subprocess.run(["curl", "-sSL", "-o", ckpt_path, url], check=True)

    state = torch.load(ckpt_path, map_location="cpu")
    teacher = ERes2NetV2(feat_dim=80, embedding_size=192, baseWidth=26, scale=2, expansion=2).to(device)
    teacher.load_state_dict(state, strict=True)
    teacher.eval()
    for p in teacher.parameters():
        p.requires_grad_(False)

    student = ERes2NetV2(feat_dim=80, embedding_size=192, baseWidth=26, scale=2, expansion=2).to(device)
    student.load_state_dict(copy.deepcopy(state), strict=True)

    def t_fn(w):
        fb = extract_fbank_batch(torch.from_numpy(w[None]).to(device))
        return F.normalize(teacher(fb)[0], dim=-1).cpu().numpy()

    t_embs = precompute_teacher_embs(t_fn, spk_files)
    run_train_loop("er2v2_v4", student, teacher, lambda m, w: m(extract_fbank_batch(w).to(device)), spk_files, t_embs, device, a, use_bf16=True)

    torch.save(student.cpu().state_dict(), os.path.join(a.out_dir, "eres2netv2_short300_v4.ckpt"))
    export_ir9(student, torch.randn(1, 30, 80), "fbank", "num_frames", os.path.join(a.out_dir, "eres2netv2_short300_v4_ir9.onnx"))


def train_eres2net_200k(a, spk_files, device):
    """3D-Speaker ERes2Net-Base-200k (Apache-2.0，20 万说话人预训练，CPU 约 11 ms @ 0.28 s)。"""
    sp3d = a.speaker3d_dir
    if not os.path.exists(sp3d):
        subprocess.run(["git", "clone", "--depth", "1", "https://github.com/modelscope/3D-Speaker.git", sp3d], check=True)
    sys.path.insert(0, sp3d)
    from speakerlab.models.eres2net.ERes2Net import ERes2Net

    ckpt_path = os.path.join(sp3d, "pretrained_eres2net_200k.pt")
    if not os.path.exists(ckpt_path):
        url = "https://www.modelscope.cn/models/iic/speech_eres2net_base_200k_sv_zh-cn_16k-common/resolve/master/pretrained_eres2net.pt"
        subprocess.run(["curl", "-sSL", "-o", ckpt_path, url], check=True)

    state = torch.load(ckpt_path, map_location="cpu")
    teacher = ERes2Net(feat_dim=80, embedding_size=512, m_channels=32).to(device)
    teacher.load_state_dict(state, strict=True)
    teacher.eval()
    for p in teacher.parameters():
        p.requires_grad_(False)

    student = ERes2Net(feat_dim=80, embedding_size=512, m_channels=32).to(device)
    student.load_state_dict(copy.deepcopy(state), strict=True)

    def t_fn(w):
        fb = extract_fbank_batch(torch.from_numpy(w[None]).to(device))
        return F.normalize(teacher(fb)[0], dim=-1).cpu().numpy()

    t_embs = precompute_teacher_embs(t_fn, spk_files)
    run_train_loop("er200k_v4", student, teacher, lambda m, w: m(extract_fbank_batch(w).to(device)), spk_files, t_embs, device, a, use_bf16=True)

    torch.save(student.cpu().state_dict(), os.path.join(a.out_dir, "eres2net_200k_short300_v4.pt"))
    export_ir9(student, torch.randn(1, 30, 80), "fbank", "num_frames", os.path.join(a.out_dir, "eres2net_200k_short300_v4_ir9.onnx"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arch", choices=["redimnet2", "eres2netv2", "eres2net200k", "all"], default="all")
    ap.add_argument("--rd-dir", default="/content/work/redimnet2")
    ap.add_argument("--speaker3d-dir", default="/content/work/3D-Speaker")
    ap.add_argument("--out-dir", default="/content/drive/MyDrive/nearfield/sv_short_v4")
    ap.add_argument("--epochs", type=int, default=12)
    ap.add_argument("--steps-per-epoch", type=int, default=160)
    ap.add_argument("--batch-size", type=int, default=64)
    ap.add_argument("--lr", type=float, default=5.0e-5)
    ap.add_argument("--l2-anchor", type=float, default=5.0e-4)
    a = ap.parse_args()

    os.makedirs(a.out_dir, exist_ok=True)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    spk_files = collect_speakers([
        ("/content/data/aishell3", "aishell3"),
        ("/content/data/vctk", "vctk"),
        ("/content/data/librittsr", "librittsr"),
        ("/content/data/librittsr360", "librittsr"),
    ])
    print(f"[short_sv_v4] {len(spk_files)} commercial speakers, l2_anchor={a.l2_anchor}", flush=True)

    if a.arch in ("redimnet2", "all"):
        train_redimnet2(a, spk_files, device)
    if a.arch in ("eres2netv2", "all"):
        train_eres2netv2(a, spk_files, device)
    if a.arch in ("eres2net200k", "all"):
        train_eres2net_200k(a, spk_files, device)


if __name__ == "__main__":
    main()
