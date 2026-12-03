"""v3 近场人声训练数据合成：严格分离近场干声目标与中/远场混响干扰及噪声。

设计要点：
1. 消除冲突监督：绝不将纯干声作为目标为 0 的负样本，也不引入纯干声他人作为干扰。
   所有干声/超近场语音均为保留目标；近处他人由后级声纹门拦截。
2. 清晰的物理 DRR/RT60 边界：
   - 保留（near）：85% 纯干声（DRR = +inf），15% 超近场（DRR +15..+25 dB, RT60 0.06..0.25 s）。
   - 压制（med）：RT60 0.16..0.32 s，校准 DRR -0.5..+5.5 dB（覆盖中等距离 rt0.2 drr+3）。
   - 压制（far）：RT60 0.30..1.10 s，校准 DRR -14.0..+0.5 dB（覆盖远处 rt0.5 drr-5 及强混响）。
   - 同时支持混入实测 RIR（如 OpenSLR SLR28，Apache-2.0）中经 DRR/RT60 筛选后的远/中场脉冲响应。
3. 六类均衡采样桶：
   - 纯近场语音（18%，覆盖 -42..-8 dBFS，锚定 >= 34.5 dB SI-SDR 及干声 0 dB 直通）
   - 近场 + 中/远场纯语音重叠（27%，含部分片段错位以训练瞬时起止切换）
   - 近场 + 中/远场 + 噪声（18%）
   - 近场 + 噪声（15%，含真实噪声与合成白/粉/有色噪声）
   - 仅中/远场语音（17%，目标全 0，重度覆盖中等与远处混响压制）
   - 仅噪声（5%，目标全 0）
"""
from __future__ import annotations

import dataclasses
import itertools
import random
import typing as tp
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from scipy.signal import oaconvolve
from torch.utils import data

AUDIO_EXTS = (".wav", ".flac", ".WAV", ".FLAC")
SPEED_OF_SOUND = 343.0


@dataclasses.dataclass
class NearFieldV3Config:
    sr: int = 16000
    segment: int = 49152  # 192 * 256 = 3.072 s（hop=256 的整数倍）
    # 六类采样桶权重（总和为 1.0）
    p_clean_only: float = 0.14
    p_near_far: float = 0.40
    p_near_far_noise: float = 0.20
    p_near_noise: float = 0.14
    p_far_only: float = 0.09
    p_noise_only: float = 0.03
    # 近场目标参数
    near_rir_prob: float = 0.15
    target_gap: tp.Tuple[float, float] = (0.0, 0.4)
    partial_activity_prob: float = 0.25  # 混合场景中目标仅在部分时段发声，兼顾起止切换与连续重叠分离
    # 远/中场干扰参数
    med_rir_prob_overlap: float = 0.40
    med_rir_prob_alone: float = 0.45
    two_far_prob: float = 0.20
    far_sir_db: tp.Tuple[float, float] = (-8.0, 15.0)
    hard_sir_prob: float = 0.65          # 偏向 -4..+6 dB 的困难重叠区间
    hard_sir_db: tp.Tuple[float, float] = (-4.0, 6.0)
    # 噪声参数
    synth_noise_prob: float = 0.25       # 白噪声/粉红噪声/有色噪声占比
    noise_reverb_prob: float = 0.40
    snr_db: tp.Tuple[float, float] = (-5.0, 28.0)
    snr_overlap_db: tp.Tuple[float, float] = (2.0, 25.0)
    # 电平与能量检测（所有桶统一电平分布，杜绝幅值捷径）
    clean_level_dbfs: tp.Tuple[float, float] = (-30.0, -12.0)
    mix_level_dbfs: tp.Tuple[float, float] = (-30.0, -12.0)
    activity_db: float = -40.0


def list_audio(dirs: tp.Sequence[str]) -> tp.List[str]:
    files: tp.List[str] = []
    for d in dirs:
        p_root = Path(d)
        if not p_root.exists():
            continue
        for p in p_root.rglob("*"):
            if p.suffix in AUDIO_EXTS:
                files.append(str(p))
    files.sort()
    return files


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x)) + 1e-12))


def active_rms(x: np.ndarray, sr: int, threshold_db: float) -> float:
    win = sr // 10
    n = len(x) // win
    if n == 0:
        return rms(x)
    seg = np.sqrt(np.mean(np.square(x[: n * win].reshape(n, win)), axis=1) + 1e-12)
    act = seg > 10 ** (threshold_db / 20) * max(seg.max(), 1e-9)
    return float(seg[act].mean()) if act.any() else rms(x)


# ---------------------------------------------------------------------------
# 校准 DRR / RT60 房间脉冲响应库
# ---------------------------------------------------------------------------

def _exp_tail(rng: np.random.Generator, sr: int, rt60: float, start: int,
              length: int, damped_hf: bool) -> np.ndarray:
    t = np.arange(length, dtype=np.float64) / sr
    noise = rng.standard_normal(length)
    if damped_hf:
        k = int(rng.integers(4, 12))
        low = np.convolve(noise, np.ones(k) / k, mode="same")
        high = noise - low
        hf_ratio = float(rng.uniform(0.45, 0.85))
        tail = low * np.exp(-6.9078 * t / rt60) + high * np.exp(-6.9078 * t / (rt60 * hf_ratio))
    else:
        tail = noise * np.exp(-6.9078 * t / rt60)
    tail[: max(1, start)] = 0.0
    return tail


def make_calibrated_rir(
    rng: np.random.Generator,
    sr: int,
    rt60: float,
    target_drr_db: float,
    max_len: int,
    style: str = "image",
) -> np.ndarray:
    """生成直达声在 k=0（幅度为 1.0）、且精确满足 target_drr_db 与 rt60 的 RIR。"""
    h_reverb = np.zeros(max_len, dtype=np.float64)
    if style == "image":
        room = np.array([rng.uniform(2.8, 9.5), rng.uniform(2.8, 8.5), rng.uniform(2.4, 4.0)])
        mic = np.array([rng.uniform(0.5, room[0] - 0.5), rng.uniform(0.5, room[1] - 0.5), rng.uniform(0.8, 1.6)])
        d0 = float(rng.uniform(0.08, 0.35) if target_drr_db >= 10.0 else rng.uniform(0.8, 4.5))
        v = rng.standard_normal(3)
        v[2] *= 0.3
        src = np.clip(mic + d0 * v / (np.linalg.norm(v) + 1e-9), 0.25, room - 0.25)
        d0 = float(np.linalg.norm(src - mic))
        delay0 = d0 / SPEED_OF_SOUND
        surf = 2.0 * (room[0] * room[1] + room[1] * room[2] + room[0] * room[2])
        alpha = np.clip((0.161 * room.prod()) / max(rt60 * surf, 1e-3), 0.02, 0.95)
        beta = float(np.sqrt(max(1e-3, 1.0 - alpha)))
        for nx, ny, nz in itertools.product(range(-2, 3), repeat=3):
            order = abs(nx) + abs(ny) + abs(nz)
            if order == 0 or order > 2:
                continue
            img = np.array([
                nx * room[0] + (src[0] if nx % 2 == 0 else room[0] - src[0]),
                ny * room[1] + (src[1] if ny % 2 == 0 else room[1] - src[1]),
                nz * room[2] + (src[2] if nz % 2 == 0 else room[2] - src[2]),
            ])
            d = float(np.linalg.norm(img - mic))
            k = int(round((d / SPEED_OF_SOUND - delay0) * sr))
            if 1 <= k < max_len:
                h_reverb[k] += (beta ** order) * d0 / max(d, 1e-3)
        nz_idx = np.where(h_reverb != 0)[0]
        first_refl = int(nz_idx[0]) if len(nz_idx) else int(rng.integers(12, 80))
        tail = _exp_tail(rng, sr, rt60, first_refl, max_len, damped_hf=True)
        # 令早期镜像反射与扩散尾巴的能量按合理比例融合，再整体缩放到精确 DRR
        early_norm = np.sqrt(np.sum(h_reverb ** 2))
        tail_norm = np.sqrt(np.sum(tail ** 2)) + 1e-12
        if early_norm > 1e-9:
            tail_ratio = float(rng.uniform(0.7, 3.0))
            h_reverb = h_reverb + tail * (early_norm * tail_ratio / tail_norm)
        else:
            h_reverb = tail
    else:
        # 直接路径 + 随机预延迟（1..12 ms）+ 指数衰减扩散尾巴（涵盖平滑与高频衰减两类）
        predelay = int(rng.integers(max(8, int(0.0008 * sr)), int(0.012 * sr)))
        damped_hf = bool(rng.random() < 0.5)
        h_reverb = _exp_tail(rng, sr, rt60, predelay, max_len, damped_hf=damped_hf)

    reverb_norm = np.sqrt(np.sum(h_reverb ** 2)) + 1e-12
    target_reverb_norm = 10.0 ** (-target_drr_db / 20.0)
    h = np.zeros(max_len, dtype=np.float32)
    h[0] = 1.0
    h[1:] = (h_reverb[1:] * (target_reverb_norm / reverb_norm)).astype(np.float32)
    return h


def _measure_real_rir(h: np.ndarray, sr: int) -> tp.Tuple[np.ndarray, float, float]:
    """对齐真实 RIR 直达峰到 k=0，归一化 h[0]=1，估计 DRR(dB) 与 RT60(s)。"""
    peak = int(np.argmax(np.abs(h)))
    h = h[peak:].astype(np.float64)
    if len(h) < int(0.1 * sr) or abs(h[0]) < 1e-6:
        return np.zeros(0, np.float32), 99.0, 0.0
    h = h / h[0]
    direct_win = max(1, int(0.0025 * sr))
    e_dir = float(np.sum(h[:direct_win] ** 2)) + 1e-12
    e_rev = float(np.sum(h[direct_win:] ** 2)) + 1e-12
    drr_db = 10.0 * np.log10(e_dir / e_rev)
    # Schroeder 后向积分估计 T30 -> RT60
    edc = np.cumsum(h[::-1] ** 2)[::-1]
    edc_db = 10.0 * np.log10(edc / (edc[0] + 1e-12) + 1e-12)
    i5 = np.where(edc_db <= -5.0)[0]
    i35 = np.where(edc_db <= -35.0)[0]
    if len(i5) and len(i35) and i35[0] > i5[0]:
        rt60 = 2.0 * (i35[0] - i5[0]) / sr
    else:
        i25 = np.where(edc_db <= -25.0)[0]
        rt60 = 3.0 * (i25[0] - i5[0]) / sr if (len(i5) and len(i25) and i25[0] > i5[0]) else 0.0
    return h.astype(np.float32), float(drr_db), float(rt60)


def build_rir_bank_v3(
    out: str,
    n_near: int = 500,
    n_med: int = 2000,
    n_far: int = 3000,
    sr: int = 16000,
    max_seconds: float = 1.0,
    seed: int = 0,
    real_rir_dirs: tp.Optional[tp.Sequence[str]] = None,
) -> None:
    """构建三池校准 RIR 库（near / med / far），可选融合真实测量 RIR（Apache-2.0 SLR28 等）。"""
    rng = np.random.default_rng(seed)
    max_len = int(sr * max_seconds)
    near, med, far = [], [], []

    for i in range(n_near):
        rt60 = float(rng.uniform(0.06, 0.25))
        drr = float(rng.uniform(15.0, 25.0))
        style = "image" if (i % 2 == 0) else "diffuse"
        near.append(make_calibrated_rir(rng, sr, rt60, drr, max_len, style=style))

    for i in range(n_med):
        rt60 = float(rng.uniform(0.16, 0.32))
        drr = float(rng.uniform(-0.5, 5.5))
        style = "image" if (i % 2 == 0) else "diffuse"
        med.append(make_calibrated_rir(rng, sr, rt60, drr, max_len, style=style))

    for i in range(n_far):
        rt60 = float(rng.uniform(0.30, 1.10))
        drr = float(rng.uniform(-14.0, 0.5))
        style = "image" if (i % 2 == 0) else "diffuse"
        far.append(make_calibrated_rir(rng, sr, rt60, drr, max_len, style=style))

    added_med, added_far = 0, 0
    if real_rir_dirs:
        for path in list_audio(real_rir_dirs):
            try:
                wav, r = sf.read(path, dtype="float32", always_2d=True)
            except Exception:
                continue
            if r != sr:
                continue
            for ch in range(min(wav.shape[1], 2)):
                h, drr_db, rt60 = _measure_real_rir(wav[:, ch], sr)
                if len(h) == 0 or rt60 < 0.16 or drr_db > 5.5:
                    continue
                padded = np.zeros(max_len, dtype=np.float32)
                L = min(len(h), max_len)
                padded[:L] = h[:L]
                if drr_db >= 0.0 and rt60 <= 0.35:
                    med.append(padded)
                    added_med += 1
                elif drr_db <= 1.0 and rt60 >= 0.25:
                    far.append(padded)
                    added_far += 1

    np.savez_compressed(
        out,
        near=np.stack(near),
        med=np.stack(med),
        far=np.stack(far),
        sr=sr,
    )
    print(
        f"[rir_v3] saved {out}: near={len(near)} med={len(med)} (+{added_med} real) "
        f"far={len(far)} (+{added_far} real)",
        flush=True,
    )


# ---------------------------------------------------------------------------
# 合成宽带/有色噪声（用于补齐白噪声/粉红噪声/麦克风底噪）
# ---------------------------------------------------------------------------

def synth_noise(rng: np.random.Generator, n: int) -> np.ndarray:
    kind = float(rng.random())
    w = rng.standard_normal(n).astype(np.float32)
    if kind < 0.45:
        return w  # 白噪声
    spec = np.fft.rfft(w)
    freqs = np.fft.rfftfreq(n)
    freqs[0] = 1.0
    if kind < 0.80:
        # 粉红噪声 1 / sqrt(f)
        spec /= np.sqrt(freqs)
    else:
        # 有色低频噪声 1 / f^alpha
        alpha = float(rng.uniform(0.6, 1.1))
        spec /= freqs ** alpha
    spec[0] = 0.0
    y = np.fft.irfft(spec, n=n).astype(np.float32)
    return y / (rms(y) + 1e-9) * 0.05


# ---------------------------------------------------------------------------
# 数据集
# ---------------------------------------------------------------------------

class NearFieldV3Dataset(data.Dataset):
    """FastEnhancer v3 近场数据集接口：返回 clean、noisy（及验证时的 wav_len）。"""

    def __init__(
        self,
        hp,
        keys: tp.List[str],
        textprocessor=None,
        mode: str = "train",
        batch_size: int = 1,
        verbose: bool = False,
    ):
        super().__init__()
        self.keys = keys
        nf = dict(getattr(hp, "nearfield", {}) or {})
        self.cfg = NearFieldV3Config(
            **{k: (tuple(v) if isinstance(v, list) else v) for k, v in nf.items()}
        )
        self.cfg.sr = hp.sampling_rate
        h = hp[mode]
        self.length = int(h["length"])
        self.fixed_seed = h.get("seed", None) if hasattr(h, "get") else getattr(h, "seed", None)
        self.speech = list_audio(h["speech_dirs"])
        self.noise = list_audio(h["noise_dirs"])
        bank = np.load(h["rir_bank"])
        self.near_rir = bank["near"]
        self.med_rir = bank["med"]
        self.far_rir = bank["far"]
        if verbose:
            print(
                f"[nearfield_v3:{mode}] speech={len(self.speech)} noise={len(self.noise)} "
                f"rir near={len(self.near_rir)} med={len(self.med_rir)} far={len(self.far_rir)}",
                flush=True,
            )

    def __len__(self) -> int:
        return self.length

    def shuffle(self, seed: int) -> None:
        self._epoch_seed = seed

    def _load(
        self,
        rng: random.Random,
        files: tp.List[str],
        n: int,
        gap: tp.Tuple[float, float] = (0.0, 0.0),
    ) -> np.ndarray:
        out = np.zeros(n, np.float32)
        pos = int(rng.uniform(0.0, gap[1]) * self.cfg.sr) if gap[1] > 0 else 0
        for _ in range(24):
            if pos >= n:
                break
            path = rng.choice(files)
            try:
                x, sr = sf.read(path, dtype="float32", always_2d=True)
            except Exception:
                continue
            x = x.mean(1)
            if sr != self.cfg.sr:
                import librosa
                x = librosa.resample(x, orig_sr=sr, target_sr=self.cfg.sr)
            if len(x) > n - pos:
                start = rng.randint(0, len(x) - (n - pos)) if pos == 0 else 0
                x = x[start : start + n - pos]
            a = active_rms(x, self.cfg.sr, self.cfg.activity_db)
            if a < 1e-5:
                continue
            out[pos : pos + len(x)] = x / a * 0.05
            pos += len(x) + int(rng.uniform(*gap) * self.cfg.sr)
        return out

    def _apply_partial_activity(self, rng: random.Random, dry: np.ndarray) -> np.ndarray:
        """随机裁出静音段（前缀/后缀/中段），让重叠样本包含「本人开口」「本人停后他人继续」等边界。"""
        n = len(dry)
        fade = int(0.015 * self.cfg.sr)
        mode = rng.randrange(3)
        out = dry.copy()
        if mode == 0:
            # 前段静音（模拟远场先说、本人后开口）
            cut = int(rng.uniform(0.20, 0.45) * n)
            out[:cut] = 0.0
            if cut + fade < n:
                out[cut : cut + fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
        elif mode == 1:
            # 后段静音（模拟本人说完、远场紧接发声，对应 ts right after me）
            cut = int(rng.uniform(0.50, 0.78) * n)
            if cut - fade >= 0:
                out[cut - fade : cut] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
            out[cut:] = 0.0
        else:
            # 中间停顿
            s0 = int(rng.uniform(0.25, 0.45) * n)
            s1 = min(n - fade - 1, s0 + int(rng.uniform(0.20, 0.35) * n))
            if s1 > s0 + 2 * fade:
                out[s0 : s0 + fade] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
                out[s0 + fade : s1 - fade] = 0.0
                out[s1 - fade : s1] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
        return out

    def _conv(self, x: np.ndarray, h: np.ndarray) -> np.ndarray:
        return oaconvolve(x, h)[: len(x)].astype(np.float32)

    def _sample_reverb_speaker(
        self, rng: random.Random, n: int, med_prob: float
    ) -> np.ndarray:
        raw = self._load(rng, self.speech, n, (0.0, 0.5))
        if rng.random() < med_prob:
            h = self.med_rir[rng.randrange(len(self.med_rir))]
        else:
            h = self.far_rir[rng.randrange(len(self.far_rir))]
        return self._conv(raw, h)

    def _sample_noise(self, rng: random.Random, np_rng: np.random.Generator, n: int) -> np.ndarray:
        if (not self.noise) or (rng.random() < self.cfg.synth_noise_prob):
            z = synth_noise(np_rng, n)
        else:
            z = self._load(rng, self.noise, n)
            if rng.random() < self.cfg.noise_reverb_prob:
                h = self.far_rir[rng.randrange(len(self.far_rir))]
                z = self._conv(z, h)
        return z

    def __getitem__(self, idx: int) -> tp.Dict[str, tp.Any]:
        c = self.cfg
        seed = (self.fixed_seed * 1_000_003 + idx) if self.fixed_seed is not None else None
        rng = random.Random(seed)
        np_rng = np.random.default_rng(rng.randrange(1 << 32))
        n = c.segment

        u = rng.random()
        p1 = c.p_clean_only
        p2 = p1 + c.p_near_far
        p3 = p2 + c.p_near_far_noise
        p4 = p3 + c.p_near_noise
        p5 = p4 + c.p_far_only

        if u < p1:
            bucket = "clean_only"
        elif u < p2:
            bucket = "near_far"
        elif u < p3:
            bucket = "near_far_noise"
        elif u < p4:
            bucket = "near_noise"
        elif u < p5:
            bucket = "far_only"
        else:
            bucket = "noise_only"

        target = np.zeros(n, np.float32)
        mix = np.zeros(n, np.float32)
        ref_level = 0.05

        has_target = bucket in ("clean_only", "near_far", "near_far_noise", "near_noise")
        has_far = bucket in ("near_far", "near_far_noise", "far_only")
        has_noise = bucket in ("near_far_noise", "near_noise", "noise_only")

        if has_target:
            dry = self._load(rng, self.speech, n, c.target_gap)
            if (has_far or has_noise) and rng.random() < c.partial_activity_prob:
                dry_masked = self._apply_partial_activity(rng, dry)
                if active_rms(dry_masked, c.sr, c.activity_db) > 1e-4:
                    dry = dry_masked
            target = dry
            if rng.random() < c.near_rir_prob:
                h = self.near_rir[rng.randrange(len(self.near_rir))]
                mix += self._conv(dry, h)
            else:
                mix += dry
            ref_level = max(active_rms(target, c.sr, c.activity_db), 1e-4)

        if has_far:
            n_far = 2 if rng.random() < c.two_far_prob else 1
            med_prob = c.med_rir_prob_overlap if has_target else c.med_rir_prob_alone
            for _ in range(n_far):
                o = self._sample_reverb_speaker(rng, n, med_prob)
                if has_target:
                    sir = rng.uniform(*c.hard_sir_db) if rng.random() < c.hard_sir_prob else rng.uniform(*c.far_sir_db)
                else:
                    sir = rng.uniform(-3.0, 6.0)
                o *= ref_level / max(active_rms(o, c.sr, c.activity_db), 1e-5) * (10.0 ** (-sir / 20.0))
                mix += o

        if has_noise or (bucket == "far_only" and rng.random() < 0.30):
            z = self._sample_noise(rng, np_rng, n)
            if has_target and has_far:
                snr = rng.uniform(*c.snr_overlap_db)
            elif has_target:
                snr = rng.uniform(*c.snr_db)
            else:
                snr = rng.uniform(5.0, 22.0) if has_far else 0.0
            z *= ref_level / max(rms(z), 1e-5) * (10.0 ** (-snr / 20.0))
            mix += z

        lvl_range = c.clean_level_dbfs if bucket == "clean_only" else c.mix_level_dbfs
        desired_rms = 10.0 ** (rng.uniform(*lvl_range) / 20.0)
        cur_rms = max(rms(mix), 1e-5)
        gain = desired_rms / cur_rms
        peak = max(float(np.abs(mix).max()) * gain, float(np.abs(target).max()) * gain, 1e-9)
        if peak > 0.98:
            gain *= 0.98 / peak

        out: tp.Dict[str, tp.Any] = {}
        if "clean" in self.keys:
            out["clean"] = torch.from_numpy((target * gain).astype(np.float32))
        if "noisy" in self.keys:
            out["noisy"] = torch.from_numpy((mix * gain).astype(np.float32))
        if "wav_len" in self.keys:
            out["wav_len"] = n
        return out
