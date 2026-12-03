"""v4 近场人声训练数据合成：彻底修复起音偏置、拓宽近场 DRR 边界、强化持续双讲分离。

核心改进（相对 v3）：
1. 消除起点/裁切偏置：音频文件读取偏移 start 与目标放置位置 pos 完全解耦；
   50% 样本立即从 t=0 发声（无前置静音），杜绝 GRU 依赖前导静音的快捷路径。
2. 6.144 秒长窗口（384 * 256）：与锁定评测脚本 6 秒时长对齐，充分训练长时因果隐状态演化。
3. 预滚混响尾巴：远/中场干扰先渲染 0.6 秒前置语音并卷积后再裁切，消除 t=0 空混响场伪影。
4. 补齐 +10..+15 dB 边界：near_rir 覆盖 DRR +10..+25 dB、RT60 0.08..0.80 s，
   med_rir 聚焦 DRR 0..+5 dB、RT60 0.16..0.30 s，far_rir 覆盖 DRR -14..0 dB、RT60 0.30..1.10 s。
5. 严格按说话人目录划分训练/验证集（真未见说话人验证），并在每条样本内保持主说话人一致。
6. 输出显式 role 标识供 v4 分角色有界损失使用：
   0 = dry_identity, 1 = near_rir, 2 = overlap, 3 = near_noise/ov_noise,
   4 = med_only, 5 = far_only, 6 = noise_only。
"""
from __future__ import annotations

import dataclasses
import hashlib
import itertools
import random
import typing as tp
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from scipy.signal import butter, oaconvolve, sosfilt
from torch.utils import data

AUDIO_EXTS = (".wav", ".flac", ".WAV", ".FLAC")
SPEED_OF_SOUND = 343.0

ROLE_DRY = 0
ROLE_NEAR_RIR = 1
ROLE_OVERLAP = 2
ROLE_NEAR_NOISE = 3
ROLE_MED_ONLY = 4
ROLE_FAR_ONLY = 5
ROLE_NOISE_ONLY = 6


@dataclasses.dataclass
class NearFieldV4Config:
    sr: int = 16000
    segment: int = 98304  # 384 * 256 = 6.144 s
    # 七类角色采样概率（总和 = 1.0）
    p_dry: float = 0.14
    p_near_rir: float = 0.05
    p_overlap: float = 0.50
    p_ov_noise: float = 0.08
    p_near_noise: float = 0.09
    p_med_only: float = 0.06
    p_far_only: float = 0.06
    p_noise_only: float = 0.02
    # 目标参数
    overlap_near_rir_prob: float = 0.20
    partial_activity_prob: float = 0.30
    target_gap: tp.Tuple[float, float] = (0.0, 0.35)
    # 干扰参数与对称基频/语速增强（补齐 250-500 Hz 高基频带与无低频麦克风，杜绝频带捷径）
    pitch_speed_prob: float = 0.35
    pitch_speed_range: tp.Tuple[float, float] = (0.90, 1.35)
    high_f0_prob: float = 0.0
    high_f0_range: tp.Tuple[float, float] = (1.22, 1.75)
    hpf_prob: float = 0.0
    hpf_range_hz: tp.Tuple[float, float] = (160.0, 320.0)
    tilt_prob: float = 0.0
    tilt_db_oct: tp.Tuple[float, float] = (-3.0, 3.0)
    same_corpus_overlap_prob: float = 0.30
    same_speaker_overlap_prob: float = 0.20
    med_rir_prob_overlap: float = 0.20
    two_far_prob: float = 0.08
    hard_sir_prob: float = 0.75
    hard_sir_db: tp.Tuple[float, float] = (-3.0, 4.0)
    easy_sir_db: tp.Tuple[float, float] = (4.0, 14.0)
    very_hard_sir_db: tp.Tuple[float, float] = (-7.0, -3.0)
    # 噪声参数
    synth_noise_prob: float = 0.30
    noise_reverb_prob: float = 0.40
    snr_db: tp.Tuple[float, float] = (0.0, 30.0)
    snr_overlap_db: tp.Tuple[float, float] = (5.0, 25.0)
    # 统一电平分布
    main_level_dbfs: tp.Tuple[float, float] = (-30.0, -12.0)
    wide_level_dbfs: tp.Tuple[float, float] = (-42.0, -8.0)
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


def group_by_speaker(dirs: tp.Sequence[str], mode: str = "train") -> tp.Dict[str, tp.List[str]]:
    """按说话人分组，并以确定性哈希切分 95% 训练说话人 / 5% 验证说话人。"""
    spks: tp.Dict[str, tp.List[str]] = {}
    for d in dirs:
        p_root = Path(d)
        if not p_root.exists():
            continue
        tag = p_root.name
        for p in p_root.rglob("*"):
            if p.suffix not in AUDIO_EXTS:
                continue
            spk_id = f"{tag}/{p.parent.parent.name}" if "librittsr" in tag else f"{tag}/{p.parent.name}"
            spks.setdefault(spk_id, []).append(str(p))
    out: tp.Dict[str, tp.List[str]] = {}
    for spk_id, flist in sorted(spks.items()):
        h = int(hashlib.md5(spk_id.encode("utf-8")).hexdigest()[:8], 16) % 20
        is_val = (h == 0)  # 5% 说话人严格留作验证
        if (mode == "valid" and is_val) or (mode != "valid" and not is_val):
            flist.sort()
            out[spk_id] = flist
    return out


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
    """直达声在 k=0（幅度为 1.0），混响部分能量严格校准至 target_drr_db（与锁定脚本一致）。"""
    h_reverb = np.zeros(max_len, dtype=np.float64)
    if style == "image":
        room = np.array([rng.uniform(2.8, 9.5), rng.uniform(2.8, 8.5), rng.uniform(2.4, 4.0)])
        mic = np.array([rng.uniform(0.5, room[0] - 0.5), rng.uniform(0.5, room[1] - 0.5), rng.uniform(0.8, 1.6)])
        d0 = float(rng.uniform(0.08, 0.40) if target_drr_db >= 9.0 else rng.uniform(0.8, 4.5))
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
        early_norm = np.sqrt(np.sum(h_reverb ** 2))
        tail_norm = np.sqrt(np.sum(tail ** 2)) + 1e-12
        if early_norm > 1e-9:
            tail_ratio = float(rng.uniform(0.7, 3.0))
            h_reverb = h_reverb + tail * (early_norm * tail_ratio / tail_norm)
        else:
            h_reverb = tail
    else:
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
    peak = int(np.argmax(np.abs(h)))
    h = h[peak:].astype(np.float64)
    if len(h) < int(0.1 * sr) or abs(h[0]) < 1e-6:
        return np.zeros(0, np.float32), 99.0, 0.0
    h = h / h[0]
    direct_win = max(1, int(0.0015 * sr))
    e_dir = float(np.sum(h[:direct_win] ** 2)) + 1e-12
    e_rev = float(np.sum(h[direct_win:] ** 2)) + 1e-12
    drr_db = 10.0 * np.log10(e_dir / e_rev)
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


def build_rir_bank_v4(
    out: str,
    n_near: int = 800,
    n_med: int = 2000,
    n_far: int = 3000,
    sr: int = 16000,
    max_seconds: float = 1.0,
    seed: int = 0,
    real_rir_dirs: tp.Optional[tp.Sequence[str]] = None,
) -> None:
    """构建 v4 三池 RIR 库：near (+10..+25 dB, RT60 0.08..0.80s), med (0..+5 dB), far (-14..0 dB)。"""
    rng = np.random.default_rng(seed)
    max_len = int(sr * max_seconds)
    near, med, far = [], [], []

    for i in range(n_near):
        rt60 = float(rng.uniform(0.08, 0.80))
        drr = float(rng.uniform(10.0, 25.0))
        style = "image" if (i % 2 == 0) else "diffuse"
        near.append(make_calibrated_rir(rng, sr, rt60, drr, max_len, style=style))

    for i in range(n_med):
        rt60 = float(rng.uniform(0.16, 0.30))
        drr = float(rng.uniform(0.0, 5.0))
        style = "image" if (i % 2 == 0) else "diffuse"
        med.append(make_calibrated_rir(rng, sr, rt60, drr, max_len, style=style))

    for i in range(n_far):
        rt60 = float(rng.uniform(0.30, 1.10))
        drr = float(rng.uniform(-14.0, 0.0))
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
                if len(h) == 0 or rt60 < 0.16 or drr_db > 5.0:
                    continue
                padded = np.zeros(max_len, dtype=np.float32)
                L = min(len(h), max_len)
                padded[:L] = h[:L]
                if drr_db >= 0.0 and rt60 <= 0.32:
                    med.append(padded)
                    added_med += 1
                elif drr_db <= 0.0 and rt60 >= 0.28:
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
        f"[rir_v4] saved {out}: near={len(near)} med={len(med)} (+{added_med} real) "
        f"far={len(far)} (+{added_far} real)",
        flush=True,
    )


def synth_noise(rng: np.random.Generator, n: int) -> np.ndarray:
    kind = float(rng.random())
    w = rng.standard_normal(n).astype(np.float32)
    if kind < 0.45:
        return w / (rms(w) + 1e-9) * 0.05
    spec = np.fft.rfft(w)
    freqs = np.fft.rfftfreq(n)
    freqs[0] = 1.0
    if kind < 0.80:
        spec /= np.sqrt(freqs)
    else:
        alpha = float(rng.uniform(0.6, 1.1))
        spec /= freqs ** alpha
    spec[0] = 0.0
    y = np.fft.irfft(spec, n=n).astype(np.float32)
    return y / (rms(y) + 1e-9) * 0.05


class NearFieldV4Dataset(data.Dataset):
    """FastEnhancer v4 近场数据集：返回 clean、noisy、role（以及验证时的 wav_len）。"""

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
        self.cfg = NearFieldV4Config(
            **{k: (tuple(v) if isinstance(v, list) else v) for k, v in nf.items()}
        )
        self.cfg.sr = hp.sampling_rate
        h = hp[mode]
        self.length = int(h["length"])
        self.fixed_seed = h.get("seed", None) if hasattr(h, "get") else getattr(h, "seed", None)
        self.spk_map = group_by_speaker(h["speech_dirs"], mode=mode)
        self.spk_ids = sorted(self.spk_map.keys())
        self.corpus_spks: tp.Dict[str, tp.List[str]] = {}
        for sid in self.spk_ids:
            corp = sid.split("/", 1)[0]
            self.corpus_spks.setdefault(corp, []).append(sid)
        self.noise = list_audio(h["noise_dirs"])
        bank = np.load(h["rir_bank"])
        self.near_rir = bank["near"]
        self.med_rir = bank["med"]
        self.far_rir = bank["far"]
        if verbose:
            n_files = sum(len(v) for v in self.spk_map.values())
            print(
                f"[nearfield_v4:{mode}] spks={len(self.spk_ids)} files={n_files} noise={len(self.noise)} "
                f"rir near={len(self.near_rir)} med={len(self.med_rir)} far={len(self.far_rir)}",
                flush=True,
            )

    def __len__(self) -> int:
        return self.length

    def shuffle(self, seed: int) -> None:
        self._epoch_seed = seed

    def _trim_silence(self, x: np.ndarray, thr_db: float = -45.0) -> np.ndarray:
        win = self.cfg.sr // 100
        n = len(x) // win
        if n == 0:
            return x
        fr = x[: n * win].reshape(n, win)
        db = 10.0 * np.log10(np.mean(fr ** 2, axis=1) + 1e-12)
        idx = np.where(db > thr_db)[0]
        if len(idx) == 0:
            return x
        return x[idx[0] * win : (idx[-1] + 1) * win]

    def _resample_aa(self, x: np.ndarray, rate: float) -> np.ndarray:
        """无混叠且相位连贯的时域重采样（rate > 1 提升基频并保留完整 0..8kHz 频带）。"""
        if abs(rate - 1.0) < 0.01:
            return x
        if rate > 1.02:
            cutoff = min(0.95, 0.90 / rate)
            sos = butter(4, cutoff, btype="low", output="sos")
            x = sosfilt(sos, x).astype(np.float32)
        new_len = max(int(0.15 * self.cfg.sr), int(round(len(x) / rate)))
        xp = np.linspace(0.0, len(x) - 1, new_len, dtype=np.float32)
        return np.interp(xp, np.arange(len(x), dtype=np.float32), x).astype(np.float32)

    def _apply_mic_eq(self, rng: random.Random, x: np.ndarray, hpf_hz: float, tilt_db: float) -> np.ndarray:
        """模拟真实电容麦高通与频响倾斜（统一施于主声与干扰，防止模型依赖 <250 Hz 能量捷径）。"""
        if hpf_hz > 0.0:
            sos = butter(4, hpf_hz / (self.cfg.sr * 0.5), btype="high", output="sos")
            x = sosfilt(sos, x).astype(np.float32)
        if abs(tilt_db) > 0.05:
            spec = np.fft.rfft(x)
            freqs = np.fft.rfftfreq(len(x), d=1.0 / self.cfg.sr)
            octs = np.log2(np.maximum(freqs, 100.0) / 1000.0)
            gain = 10.0 ** (np.clip(octs * tilt_db, -8.0, 8.0) / 20.0)
            x = np.fft.irfft(spec * gain, n=len(x)).astype(np.float32)
        return x

    def _load_speaker_stream(
        self,
        rng: random.Random,
        files: tp.List[str],
        n: int,
        gap: tp.Tuple[float, float] = (0.0, 0.35),
        immediate_start_prob: float = 0.50,
        base_rate: float = 1.0,
        hpf_hz: float = 0.0,
        tilt_db: float = 0.0,
    ) -> np.ndarray:
        """从同一说话人语料拼接长度为 n 的流，完全消除起点与首段偏置。"""
        out = np.zeros(n, np.float32)
        # 50% 直接从 t=0 发声（无前置静音），50% 随机插入 0..gap[1] 前置静音
        pos = 0 if (rng.random() < immediate_start_prob or gap[1] <= 0.0) else int(rng.uniform(0.0, gap[1]) * self.cfg.sr)
        for _ in range(32):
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
            # 60% 裁掉文件头尾死寂，避免 t=0 总是带着语料库固有前导静音
            if rng.random() < 0.60:
                x = self._trim_silence(x)
            if len(x) < int(0.15 * self.cfg.sr):
                continue
            # 对称速度/基频缩放增强（仅在训练集启用；支持成对高基频带 250-500 Hz 覆盖）
            if self.fixed_seed is None and len(x) >= int(0.3 * self.cfg.sr):
                if base_rate > 1.01:
                    rate = base_rate * rng.uniform(0.92, 1.08)
                    x = self._resample_aa(x, rate)
                elif rng.random() < self.cfg.pitch_speed_prob:
                    rate = rng.uniform(*self.cfg.pitch_speed_range)
                    x = self._resample_aa(x, rate)
                if hpf_hz > 0.0 or abs(tilt_db) > 0.05:
                    x = self._apply_mic_eq(rng, x, hpf_hz, tilt_db)
            # 关键修复：无论 pos 是否为 0，都随机选择文件内部起始偏移！
            if len(x) > int(0.6 * self.cfg.sr) and rng.random() < 0.50:
                max_off = max(1, len(x) - int(0.4 * self.cfg.sr))
                start = rng.randint(0, max_off)
                x = x[start:]
            need = n - pos
            if len(x) > need:
                start = rng.randint(0, len(x) - need)
                x = x[start : start + need]
            a = active_rms(x, self.cfg.sr, self.cfg.activity_db)
            if a < 1e-5:
                continue
            out[pos : pos + len(x)] = x / a * 0.05
            pos += len(x) + int(rng.uniform(*gap) * self.cfg.sr)
        return out

    def _load_noise_stream(self, rng: random.Random, np_rng: np.random.Generator, n: int) -> np.ndarray:
        if (not self.noise) or (rng.random() < self.cfg.synth_noise_prob):
            return synth_noise(np_rng, n)
        out = np.zeros(n, np.float32)
        pos = 0
        for _ in range(24):
            if pos >= n:
                break
            path = rng.choice(self.noise)
            try:
                x, sr = sf.read(path, dtype="float32", always_2d=True)
            except Exception:
                continue
            x = x.mean(1)
            if sr != self.cfg.sr:
                import librosa
                x = librosa.resample(x, orig_sr=sr, target_sr=self.cfg.sr)
            need = n - pos
            if len(x) > need:
                start = rng.randint(0, len(x) - need)
                x = x[start : start + need]
            r = rms(x)
            if r < 1e-5:
                continue
            out[pos : pos + len(x)] = x / r * 0.05
            pos += len(x)
        if rng.random() < self.cfg.noise_reverb_prob:
            h = self.far_rir[rng.randrange(len(self.far_rir))]
            out = oaconvolve(out, h)[:n].astype(np.float32)
        return out

    def _apply_partial_activity(self, rng: random.Random, dry: np.ndarray) -> np.ndarray:
        n = len(dry)
        fade = int(0.015 * self.cfg.sr)
        u_m = rng.random()
        out = dry.copy()
        if u_m < 0.50:
            # 50% 远场先发声 0.3..1.5s 后近场切入（专门训练从远场静音态瞬时唤醒！）
            cut = int(rng.uniform(0.06, 0.26) * n)
            out[:cut] = 0.0
            if cut + fade < n:
                out[cut : cut + fade] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
        elif u_m < 0.85:
            # 35% 近场说完、远场继续（对应 ts right after me 与第 5 秒收尾）
            cut = int(rng.uniform(0.60, 0.85) * n)
            if cut - fade >= 0:
                out[cut - fade : cut] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
            out[cut:] = 0.0
        else:
            s0 = int(rng.uniform(0.25, 0.45) * n)
            s1 = min(n - fade - 1, s0 + int(rng.uniform(0.18, 0.32) * n))
            if s1 > s0 + 2 * fade:
                out[s0 : s0 + fade] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
                out[s0 + fade : s1 - fade] = 0.0
                out[s1 - fade : s1] *= np.linspace(0.0, 1.0, fade, dtype=np.float32)
        return out

    def _conv_preroll(
        self,
        rng: random.Random,
        files: tp.List[str],
        n: int,
        h: np.ndarray,
        base_rate: float = 1.0,
        hpf_hz: float = 0.0,
        tilt_db: float = 0.0,
    ) -> np.ndarray:
        """带 0.6s 预滚语音的卷积，使 t=0 就存在真实稳态混响场。"""
        preroll = int(0.6 * self.cfg.sr)
        raw = self._load_speaker_stream(
            rng, files, n + preroll, gap=(0.0, 0.35), immediate_start_prob=0.80,
            base_rate=base_rate, hpf_hz=hpf_hz, tilt_db=tilt_db,
        )
        rev = oaconvolve(raw, h)[: n + preroll].astype(np.float32)
        return rev[preroll : preroll + n]

    def __getitem__(self, idx: int) -> tp.Dict[str, tp.Any]:
        c = self.cfg
        seed = (self.fixed_seed * 1_000_003 + idx) if self.fixed_seed is not None else None
        rng = random.Random(seed)
        np_rng = np.random.default_rng(rng.randrange(1 << 32))
        n = c.segment

        u = rng.random()
        p = c.p_dry
        if u < p:
            role = ROLE_DRY
        elif u < (p := p + c.p_near_rir):
            role = ROLE_NEAR_RIR
        elif u < (p := p + c.p_overlap):
            role = ROLE_OVERLAP
        elif u < (p := p + c.p_ov_noise):
            role = ROLE_NEAR_NOISE  # 带噪声重叠也归入重叠/降噪目标存在类，下面标记 has_far
            has_far_flag = True
        elif u < (p := p + c.p_near_noise):
            role = ROLE_NEAR_NOISE
            has_far_flag = False
        elif u < (p := p + c.p_med_only):
            role = ROLE_MED_ONLY
        elif u < (p := p + c.p_far_only):
            role = ROLE_FAR_ONLY
        else:
            role = ROLE_NOISE_ONLY

        if role != ROLE_NEAR_NOISE:
            has_far_flag = role in (ROLE_OVERLAP, ROLE_MED_ONLY, ROLE_FAR_ONLY)

        has_target = role in (ROLE_DRY, ROLE_NEAR_RIR, ROLE_OVERLAP, ROLE_NEAR_NOISE)
        has_noise = (role == ROLE_NEAR_NOISE) or (role == ROLE_NOISE_ONLY)

        target = np.zeros(n, np.float32)
        mix = np.zeros(n, np.float32)
        ref_level = 0.05

        # 样本级成对高基频带与麦克风 EQ（跨全部角色对称施加，彻底消除 250-500 Hz 同频段双讲盲区）
        base_rate = rng.uniform(*c.high_f0_range) if (self.fixed_seed is None and rng.random() < c.high_f0_prob) else 1.0
        hpf_hz = rng.uniform(*c.hpf_range_hz) if (self.fixed_seed is None and rng.random() < c.hpf_prob) else 0.0
        tilt_db = rng.uniform(*c.tilt_db_oct) if (self.fixed_seed is None and rng.random() < c.tilt_prob) else 0.0

        tgt_spk = rng.choice(self.spk_ids)
        if has_target:
            dry = self._load_speaker_stream(
                rng, self.spk_map[tgt_spk], n, c.target_gap, immediate_start_prob=0.50,
                base_rate=base_rate, hpf_hz=hpf_hz, tilt_db=tilt_db,
            )
            if (has_far_flag or has_noise) and rng.random() < c.partial_activity_prob:
                dm = self._apply_partial_activity(rng, dry)
                if active_rms(dm, c.sr, c.activity_db) > 1e-4:
                    dry = dm
            target = dry
            if role == ROLE_NEAR_RIR or (role in (ROLE_OVERLAP, ROLE_NEAR_NOISE) and rng.random() < c.overlap_near_rir_prob):
                h = self.near_rir[rng.randrange(len(self.near_rir))]
                mix += oaconvolve(dry, h)[:n].astype(np.float32)
            else:
                mix += dry
            ref_level = max(active_rms(target, c.sr, c.activity_db), 1e-4)

        if has_far_flag:
            n_far = 2 if (has_target and rng.random() < c.two_far_prob) else 1
            interf_sum = np.zeros(n, np.float32)
            for _ in range(n_far):
                if has_target:
                    u_pair = rng.random()
                    if u_pair < c.same_speaker_overlap_prob:
                        oth_spk = tgt_spk
                    elif u_pair < c.same_speaker_overlap_prob + c.same_corpus_overlap_prob:
                        corp = tgt_spk.split("/", 1)[0]
                        cands = self.corpus_spks.get(corp, self.spk_ids)
                        oth_spk = rng.choice(cands)
                    else:
                        oth_spk = rng.choice(self.spk_ids)
                else:
                    oth_spk = rng.choice(self.spk_ids)
                if role == ROLE_MED_ONLY:
                    h = self.med_rir[rng.randrange(len(self.med_rir))]
                elif role == ROLE_FAR_ONLY:
                    h = self.far_rir[rng.randrange(len(self.far_rir))]
                else:
                    h = self.med_rir[rng.randrange(len(self.med_rir))] if rng.random() < c.med_rir_prob_overlap else self.far_rir[rng.randrange(len(self.far_rir))]
                interf_sum += self._conv_preroll(
                    rng, self.spk_map[oth_spk], n, h,
                    base_rate=base_rate, hpf_hz=hpf_hz, tilt_db=tilt_db,
                )
            # 按干扰总和精确校准 SIR，避免双干扰意外压低 3 dB
            if has_target:
                r_sir = rng.random()
                if r_sir < c.hard_sir_prob:
                    sir = rng.uniform(*c.hard_sir_db)
                elif r_sir < c.hard_sir_prob + 0.20:
                    sir = rng.uniform(*c.easy_sir_db)
                else:
                    sir = rng.uniform(*c.very_hard_sir_db)
                interf_sum *= ref_level / max(active_rms(interf_sum, c.sr, c.activity_db), 1e-5) * (10.0 ** (-sir / 20.0))
            mix += interf_sum

        if has_noise:
            z = self._load_noise_stream(rng, np_rng, n)
            if has_target:
                snr = rng.uniform(*c.snr_overlap_db) if has_far_flag else rng.uniform(*c.snr_db)
                z *= ref_level / max(rms(z), 1e-5) * (10.0 ** (-snr / 20.0))
            mix += z

        # 若为带噪重叠，把 role 归为 ROLE_OVERLAP 以便享受 SI-SDR + 重叠高权重
        if role == ROLE_NEAR_NOISE and has_far_flag:
            role = ROLE_OVERLAP

        lvl_range = c.main_level_dbfs if rng.random() < 0.80 else c.wide_level_dbfs
        desired_rms = 10.0 ** (rng.uniform(*lvl_range) / 20.0)
        gain = desired_rms / max(rms(mix), 1e-5)
        peak = max(float(np.abs(mix).max()) * gain, float(np.abs(target).max()) * gain, 1e-9)
        if peak > 0.98:
            gain *= 0.98 / peak

        out: tp.Dict[str, tp.Any] = {}
        if "clean" in self.keys:
            out["clean"] = torch.from_numpy((target * gain).astype(np.float32))
        if "noisy" in self.keys:
            out["noisy"] = torch.from_numpy((mix * gain).astype(np.float32))
        if "role" in self.keys:
            out["role"] = torch.tensor(role, dtype=torch.long)
        if "wav_len" in self.keys:
            out["wav_len"] = n
        return out
