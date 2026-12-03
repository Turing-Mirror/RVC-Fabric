"""v3 面向 <=0.30s 开口放行与 0 误放行的短窗说话人验证蒸馏脚本。

相对 v2 的关键升级（全商用语料与商用预训练权重，零测试集泄露）：
1. 时间戳保真起音裁切（Timestamp-Preserving Onset Crops）：
   - 60% 样本直接从 -35 dB 起音帧（带 30 ms pre-roll）向后截取连续 0.18..0.60 s 原始音频，
     保留真实开口清辅音、气声与短停顿，彻底消除 v2 `voiced_only` 拼接造成的 40-60 ms 流式延迟失配；
   - 40% 样本随机截取活跃中段，维持连续流防误放行稳定性。
2. 部署形态情景式（Episodic）跨句成对训练 + 低 FAR 尾部排序损失：
   - 每个 batch 采样 B 位互不相同说话人，每人两条互不重叠的话语（起音查询 q + 另一句短窗注册 e）；
   - 同时优化：教师长窗对齐（loss_distill）、跨句短窗一致性（loss_s2s）、全库 CosFace（loss_ce）、
     以及批内最难异人短窗尾部间隔（loss_tail_rank：直接拉大 min(正例) - max(最难异人) 间隔）。
3. 支持三种正交商用架构（各自保留独立长窗教师，避免嵌入空间坍缩）：
   - `campp`      : 3D-Speaker CAM++（Apache-2.0，D-TDNN + 上下文门控，CPU 约 4 ms @ 0.30 s）
   - `eres2netv2` : 3D-Speaker ERes2NetV2（Apache-2.0，Res2Net 多尺度，CPU 约 15 ms @ 0.30 s）
   - `redimnet2`  : PalabraAI ReDimNet2-B3（MIT，同基 B3-PTN -> B3-LM 自蒸馏，CPU 约 12 ms @ 0.30 s）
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
    if r != SR or len(x) < int(0.35 * SR):
        return np.zeros(0, np.float32)
    return (x / (np.abs(x).max() + 1e-9) * 0.5).astype(np.float32)


def trim_onset(x: np.ndarray, thr_db: float = -35.0, preroll_ms: int = 30) -> np.ndarray:
    """保留自然语流起音（含前导 30 ms pre-roll 与后续清辅音/短停顿），与实时流式门控完全一致。"""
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


def voiced_only(x: np.ndarray, thr_db: float = -38.0) -> np.ndarray:
    win = SR // 100
    n = len(x) // win
    if n == 0:
        return np.zeros(0, np.float32)
    fr = x[: n * win].reshape(n, win)
    db = 10.0 * np.log10(np.mean(fr ** 2, axis=1) + 1e-12)
    return fr[db > thr_db].reshape(-1).astype(np.float32)


def spectral_tilt(w: np.ndarray, db_per_oct: float) -> np.ndarray:
    n = len(w)
    spec = np.fft.rfft(w)
    freqs = np.fft.rfftfreq(n, d=1.0 / SR)
    octaves = np.log2(np.maximum(freqs, 100.0) / 1000.0)
    gain = 10.0 ** (np.clip(octaves * db_per_oct, -6.0, 6.0) / 20.0)
    return np.fft.irfft(spec * gain, n=n).astype(np.float32)


def augment_wave(w: np.ndarray) -> np.ndarray:
    gain = 10.0 ** (random.uniform(-14.0, 4.0) / 20.0)
    w = w * gain
    if random.random() < 0.35:
        w = spectral_tilt(w, random.uniform(-1.8, 1.8))
    if random.random() < 0.30:
        snr = random.uniform(18.0, 36.0)
        sig_rms = float(np.sqrt(np.mean(w ** 2) + 1e-12))
        w = w + np.random.randn(len(w)).astype(np.float32) * (sig_rms * (10.0 ** (-snr / 20.0)))
    return np.clip(w, -0.98, 0.98).astype(np.float32)


def sample_crop(path: str, max_samples: int, onset_prob: float) -> np.ndarray:
    raw = load_raw_16k(path)
    if len(raw) < int(0.35 * SR):
        return np.zeros(0, np.float32)
    if random.random() < onset_prob:
        # 时间戳保真起音前缀（不删清辅音）
        seg = trim_onset(raw, thr_db=-35.0, preroll_ms=random.choice([0, 20, 40]))
    else:
        # 活跃发声段随机裁切
        seg = voiced_only(raw, thr_db=-40.0)
    if len(seg) < 4000:
        return np.zeros(0, np.float32)
    if len(seg) >= max_samples:
        if random.random() < onset_prob:
            p0 = random.randint(0, min(len(seg) - max_samples, int(0.04 * SR)))
        else:
            p0 = random.randint(0, len(seg) - max_samples)
        w = seg[p0 : p0 + max_samples].copy()
    else:
        # 短句右侧补零或循环，确保起音位于样本前端
        if len(seg) >= int(0.45 * SR):
            w = np.pad(seg, (0, max_samples - len(seg)))
        else:
            reps = (max_samples + len(seg) - 1) // len(seg)
            w = np.tile(seg, reps)[:max_samples].copy()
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
                w = voiced_only(load_raw_16k(f), thr_db=-38.0)
                if len(w) < int(0.8 * SR):
                    continue
                embs.append(teacher_fn(w[: 4 * SR]))
            if embs:
                m = np.mean(embs, axis=0)
                t_embs[spk] = (m / (np.linalg.norm(m) + 1e-9)).astype(np.float32)
            if (i + 1) % 100 == 0:
                print(f"[teacher] {i+1}/{len(spk_files)} speakers cached", flush=True)
    return t_embs


class EpisodicPairDataset(Dataset):
    """每次返回同一说话人的两条互不重叠话语（起音查询 q + 短窗注册 e）与长窗教师原型。"""

    def __init__(self, spk_files: dict, t_embs: dict, max_samples: int = 12800, steps_per_epoch: int = 200, batch_size: int = 64):
        self.spks = sorted(t_embs.keys())
        self.spk_files = spk_files
        self.t_embs = t_embs
        self.max_samples = max_samples
        self.batch_size = batch_size
        self.length = steps_per_epoch * batch_size
        self._epoch_order = []
        self._build_epoch_order()

    def _build_epoch_order(self):
        # 保证同一 batch 内 B 位说话人互不重复，避免批内伪负例冲突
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

        wq = np.zeros(self.max_samples, np.float32)
        for cand_f in [pair[0]] + random.sample(flist, min(4, len(flist))):
            c = sample_crop(cand_f, self.max_samples, onset_prob=0.65)
            if c.size == self.max_samples:
                wq = c
                break

        we = np.zeros(self.max_samples, np.float32)
        for cand_f in [pair[1]] + random.sample(flist, min(4, len(flist))):
            c = sample_crop(cand_f, self.max_samples, onset_prob=0.35)
            if c.size == self.max_samples:
                we = c
                break

        return torch.from_numpy(wq), torch.from_numpy(we), torch.from_numpy(self.t_embs[spk]), sid


def episodic_losses(eq: torch.Tensor, ee: torch.Tensor, t_emb: torch.Tensor, spk_id: torch.Tensor, proto_mat: torch.Tensor):
    # 1. 长窗教师锚定 + 跨句短窗一致性
    loss_distill = (1.0 - (eq * t_emb).sum(dim=-1)).mean() + 0.5 * (1.0 - (ee * t_emb).sum(dim=-1)).mean()
    pos_s2s = (eq * ee).sum(dim=-1)
    loss_s2s = (1.0 - pos_s2s).mean()

    # 2. 全库 CosFace
    logits_bank = eq @ proto_mat.T
    one_hot = F.one_hot(spk_id, num_classes=proto_mat.size(0)).to(logits_bank.dtype)
    loss_ce = F.cross_entropy((logits_bank - 0.22 * one_hot) * 28.0, spk_id)

    # 3. 全库 Top-12 最难异人原型压制
    neg_bank = logits_bank.masked_fill(one_hot.bool(), -2.0)
    top_bank, _ = torch.topk(neg_bank, k=min(12, proto_mat.size(0) - 1), dim=-1)
    loss_hn_bank = F.relu(top_bank - 0.16).pow(2).mean()

    # 4. 批内短窗对短窗（s2s）低 FAR 尾部排序与绝对压制（直接优化 min(pos) - max(neg) 间隔！）
    sim_mat = eq @ ee.T  # [B, B]
    same_mask = spk_id.unsqueeze(1) == spk_id.unsqueeze(0)
    neg_s2s = sim_mat.masked_fill(same_mask, -2.0)
    top_s2s, _ = torch.topk(neg_s2s, k=min(8, sim_mat.size(1) - 1), dim=-1)
    # 既要求最难异人低于绝对阈值 0.22，又要求每个正例高于最难异人至少 0.35 间隔
    loss_tail = F.relu(top_s2s - 0.22).pow(2).mean() + 0.5 * F.relu(top_s2s - pos_s2s.unsqueeze(1) + 0.35).pow(2).mean()

    total = loss_distill + 0.8 * loss_s2s + 0.22 * loss_ce + 2.5 * loss_hn_bank + 2.5 * loss_tail
    return total, loss_distill, loss_s2s, loss_tail


def run_train_loop(tag, student, embed_fn, spk_files, t_embs, device, a, use_bf16=True):
    spks_sorted = sorted(t_embs.keys())
    proto_mat = torch.from_numpy(np.stack([t_embs[s] for s in spks_sorted])).to(device)
    ds = EpisodicPairDataset(spk_files, t_embs, max_samples=12800, steps_per_epoch=a.steps_per_epoch, batch_size=a.batch_size)
    opt = torch.optim.AdamW(student.parameters(), lr=a.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=a.epochs, eta_min=1e-6)

    q_crops = [2880, 3200, 3840, 4160, 4480, 4800, 4800, 5600]  # 0.18..0.35s 重点覆盖 0.26..0.30s
    e_crops = [4480, 4800, 4800, 6400, 8000, 12800]             # 0.28..0.80s 注册/长缓冲

    for ep in range(1, a.epochs + 1):
        ds._build_epoch_order()
        dl = DataLoader(ds, batch_size=a.batch_size, shuffle=False, num_workers=2, drop_last=True)
        student.train()
        t0 = time.perf_counter()
        td = ts = tt = 0.0
        nb = 0
        for wq, we, t_emb, sid in dl:
            cq = random.choice(q_crops)
            ce = random.choice(e_crops)
            wq_c = wq[:, :cq]
            we_c = we[:, :ce]
            t_emb = t_emb.to(device, non_blocking=True)
            sid = sid.to(device, non_blocking=True)

            opt.zero_grad(set_to_none=True)
            amp_dtype = torch.bfloat16 if use_bf16 else torch.float16
            with torch.amp.autocast("cuda", dtype=amp_dtype):
                eq = F.normalize(embed_fn(student, wq_c).float(), dim=-1)
                ee = F.normalize(embed_fn(student, we_c).float(), dim=-1)
                loss, ld, ls, lt = episodic_losses(eq, ee, t_emb, sid, proto_mat)

            loss.backward()
            torch.nn.utils.clip_grad_norm_(student.parameters(), 3.0)
            opt.step()

            td += float(ld.item()); ts += float(ls.item()); tt += float(lt.item()); nb += 1
        sched.step()
        print(
            f"[{tag}] Ep {ep:02d}/{a.epochs} ({time.perf_counter()-t0:.1f}s) "
            f"distill={td/nb:.4f} s2s={ts/nb:.4f} tail={tt/nb:.5f} lr={sched.get_last_lr()[0]:.2e}",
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


def train_campp(a, spk_files, device):
    """3D-Speaker CAM++ (Apache-2.0) 自蒸馏：独立 D-TDNN + 上下文掩蔽架构。"""
    sp3d = a.speaker3d_dir
    if not os.path.exists(sp3d):
        subprocess.run(["git", "clone", "--depth", "1", "https://github.com/modelscope/3D-Speaker.git", sp3d], check=True)
    sys.path.insert(0, sp3d)
    from speakerlab.models.campplus.DTDNN import CAMPPlus

    ckpt_path = os.path.join(sp3d, "campplus_cn_en_common.pt")
    if not os.path.exists(ckpt_path):
        url = "https://www.modelscope.cn/models/iic/speech_campplus_sv_zh_en_16k-common_advanced/resolve/master/campplus_cn_en_common.pt"
        subprocess.run(["curl", "-sSL", "-o", ckpt_path, url], check=True)

    state = torch.load(ckpt_path, map_location="cpu")
    teacher = CAMPPlus(feat_dim=80, embedding_size=192).to(device)
    teacher.load_state_dict(state, strict=True)
    teacher.eval()
    for p in teacher.parameters():
        p.requires_grad_(False)

    student = CAMPPlus(feat_dim=80, embedding_size=192).to(device)
    student.load_state_dict(state, strict=True)

    def t_fn(w):
        fb = extract_fbank_batch(torch.from_numpy(w[None]).to(device))
        return F.normalize(teacher(fb)[0], dim=-1).cpu().numpy()

    t_embs = precompute_teacher_embs(t_fn, spk_files)
    run_train_loop("campp_v3", student, lambda m, w: m(extract_fbank_batch(w).to(device)), spk_files, t_embs, device, a, use_bf16=True)

    torch.save(student.cpu().state_dict(), os.path.join(a.out_dir, "campplus_short300_v3.pt"))
    export_ir9(student, torch.randn(1, 30, 80), "fbank", "num_frames", os.path.join(a.out_dir, "campplus_short300_v3_ir9.onnx"))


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
    student.load_state_dict(state, strict=True)

    def t_fn(w):
        fb = extract_fbank_batch(torch.from_numpy(w[None]).to(device))
        return F.normalize(teacher(fb)[0], dim=-1).cpu().numpy()

    t_embs = precompute_teacher_embs(t_fn, spk_files)
    run_train_loop("er2_v3", student, lambda m, w: m(extract_fbank_batch(w).to(device)), spk_files, t_embs, device, a, use_bf16=True)

    torch.save(student.cpu().state_dict(), os.path.join(a.out_dir, "eres2netv2_short300_v3.ckpt"))
    export_ir9(student, torch.randn(1, 30, 80), "fbank", "num_frames", os.path.join(a.out_dir, "eres2netv2_short300_v3_ir9.onnx"))


def train_redimnet2(a, spk_files, device):
    """PalabraAI ReDimNet2-B3 (MIT) 同基自蒸馏（B3-PTN -> B3-LM），无跨基旋转失配。"""
    sys.path.insert(0, a.rd_dir)
    from redimnet2 import ReDimNet2Wrap

    lm_pt = os.path.join(a.rd_dir, "b3-vb2+vox2+cnc2_v0-lm.pt")
    if not os.path.exists(lm_pt):
        subprocess.run(["curl", "-sSL", "-o", lm_pt, "https://github.com/PalabraAI/redimnet2/releases/download/v1.0.0/b3-vb2+vox2+cnc2_v0-lm.pt"], check=True)
    ptn_pt = os.path.join(a.rd_dir, "b3-vb2+vox2+cnc2_v0-ptn.pt")
    if not os.path.exists(ptn_pt):
        subprocess.run(["curl", "-sSL", "-o", ptn_pt, "https://github.com/PalabraAI/redimnet2/releases/download/v1.0.0/b3-vb2+vox2+cnc2_v0-ptn.pt"], check=True)

    ckpt_t = torch.load(lm_pt, map_location=device)
    teacher = ReDimNet2Wrap(**ckpt_t["model_config"]).to(device)
    teacher.load_state_dict(ckpt_t["state_dict"])
    teacher.eval()
    for p in teacher.parameters():
        p.requires_grad_(False)

    ckpt_s = torch.load(ptn_pt, map_location=device)
    student = ReDimNet2Wrap(**ckpt_s["model_config"]).to(device)
    student.load_state_dict(ckpt_s["state_dict"])

    def t_fn(w):
        return F.normalize(teacher(torch.from_numpy(w[None]).to(device))[0], dim=-1).cpu().numpy()

    t_embs = precompute_teacher_embs(t_fn, spk_files)
    run_train_loop("rd2_b3_v3", student, lambda m, w: m(w.to(device, non_blocking=True)), spk_files, t_embs, device, a, use_bf16=True)

    torch.save({"model_config": ckpt_s["model_config"], "state_dict": student.cpu().state_dict()}, os.path.join(a.out_dir, "redimnet2_b3_short300_v3.pt"))
    export_ir9(student, torch.randn(1, 4800), "input_values", "num_samples", os.path.join(a.out_dir, "redimnet2_b3_short300_v3_ir9.onnx"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arch", choices=["campp", "eres2netv2", "redimnet2", "all"], default="all")
    ap.add_argument("--rd-dir", default="/content/work/redimnet2")
    ap.add_argument("--speaker3d-dir", default="/content/work/3D-Speaker")
    ap.add_argument("--out-dir", default="/content/drive/MyDrive/nearfield/sv_short_v3")
    ap.add_argument("--epochs", type=int, default=16)
    ap.add_argument("--steps-per-epoch", type=int, default=180)
    ap.add_argument("--batch-size", type=int, default=64)
    ap.add_argument("--lr", type=float, default=1.0e-4)
    a = ap.parse_args()

    os.makedirs(a.out_dir, exist_ok=True)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    spk_files = collect_speakers([
        ("/content/data/aishell3", "aishell3"),
        ("/content/data/vctk", "vctk"),
        ("/content/data/librittsr", "librittsr"),
        ("/content/data/librittsr360", "librittsr"),
    ])
    print(f"[short_sv_v3] {len(spk_files)} commercial speakers", flush=True)

    if a.arch in ("campp", "all"):
        train_campp(a, spk_files, device)
    if a.arch in ("eres2netv2", "all"):
        train_eres2netv2(a, spk_files, device)
    if a.arch in ("redimnet2", "all"):
        train_redimnet2(a, spk_files, device)


if __name__ == "__main__":
    main()
