"""v7 Clean Commercial Near-Field Training Data Synthesis.

Key fixes over v6:
1. 100% Studio-Clean Commercial Speech ONLY (`aishell3` Apache-2.0, `vctk` CC-BY-4.0,
   `librittsr` CC-BY-4.0). `fleurs_ja_train` is quarantined completely because its
   home-mic reverb/noise poisoned clean targets, rt0.2, white noise, and overlap.
2. Band-Limited Resampling (`scipy.signal.resample_poly`):
   - Eliminates 5-8 kHz aliasing artifacts introduced by raw `np.interp` in v6.
3. Physically Accurate Transition Synthesis:
   - Gates source speech activity BEFORE RIR convolution so room onsets and reverb tails
     develop naturally rather than splicing pre-convolved audio onto digital silence.
   - Emits dual-window `onset_mask` (2.0 on first 128 ms, 1.0 on 128-512 ms).
4. Explicit Two-Stage Curriculum (`NearFieldV7Config.for_stage(1 | 2)`):
   - Stage 1: Quality & separation first (0% transitions, 50% overlap [40% med / 60% far],
     20% clean/near, 18% near+noise, 12% target-absent).
   - Stage 2: Transition & suppression margin refinement (18% physically realistic T1-T6
     transitions + 82% core separation/quality).
"""
from __future__ import annotations

import dataclasses
from fractions import Fraction
import math
import random
import typing as tp
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from scipy.signal import butter, oaconvolve, resample_poly, sosfilt
from torch.utils import data

from nearfield_data_v6 import (
    _apply_random_mic_eq,
    active_rms,
    build_rir_bank_v6,
    group_by_speaker,
    list_audio,
    make_calibrated_rir_v6,
    rms,
)


def make_broadband_diffuse_rir(
    rng: np.random.Generator, sr: int, rt60: float, target_drr_db: float, max_len: int
) -> np.ndarray:
    """Hard-walled broadband diffuse RIR (minimal HF damping, covers tiled/glass rooms & rt0.2 benchmarks)."""
    t = np.arange(max_len, dtype=np.float64) / sr
    predelay = int(rng.integers(max(8, int(0.0008 * sr)), int(0.012 * sr)))
    tail = rng.standard_normal(max_len) * np.exp(-6.9078 * t / rt60)
    tail[:predelay] = 0.0
    reverb_norm = np.sqrt(np.sum(tail ** 2)) + 1e-12
    target_reverb_norm = 10.0 ** (-target_drr_db / 20.0)
    h = np.zeros(max_len, dtype=np.float32)
    h[0] = 1.0
    h[1:] = (tail[1:] * (target_reverb_norm / reverb_norm)).astype(np.float32)
    return h


def build_rir_bank_v8(
    out: str,
    n_near: int = 1000,
    n_med: int = 2000,
    n_far: int = 2400,
    sr: int = 16000,
    max_seconds: float = 1.0,
    seed: int = 801,
    real_rir_dirs: tp.Optional[tp.Sequence[str]] = None,
) -> None:
    """Build v8 RIR bank: extends near DRR to [+7.5, +25] dB (protects real close-mic rooms like AMI IHM / MAGICDATA)
    while keeping a clean +2.5 dB guard band above med [0.0, +5.0] dB (45% broadband hard-walled rooms)."""
    from nearfield_data_v6 import _measure_real_rir

    rng = np.random.default_rng(seed)
    max_len = int(sr * max_seconds)
    near, med, far = [], [], []
    real_near, real_med, real_far = [], [], []

    for i in range(n_near):
        rt60 = float(rng.uniform(0.08, 0.75))
        drr = float(rng.uniform(7.5, 25.0))
        near.append(make_calibrated_rir_v6(rng, sr, rt60, drr, max_len, style="image" if i % 2 == 0 else "diffuse"))

    for i in range(n_med):
        rt60 = float(rng.uniform(0.15, 0.34))
        drr = float(rng.uniform(0.0, 5.0))
        if rng.random() < 0.45:
            med.append(make_broadband_diffuse_rir(rng, sr, rt60, drr, max_len))
        else:
            med.append(make_calibrated_rir_v6(rng, sr, rt60, drr, max_len, style="image" if i % 2 == 0 else "diffuse"))

    for i in range(n_far):
        rt60 = float(rng.uniform(0.30, 1.30))
        drr = float(rng.uniform(-14.0, 0.0))
        if rng.random() < 0.30:
            far.append(make_broadband_diffuse_rir(rng, sr, rt60, drr, max_len))
        else:
            far.append(make_calibrated_rir_v6(rng, sr, rt60, drr, max_len, style="image" if i % 2 == 0 else "diffuse"))

    if real_rir_dirs:
        for path in list_audio(real_rir_dirs):
            try:
                wav, r = sf.read(path, dtype="float32", always_2d=True)
            except Exception:
                continue
            if r != sr:
                continue
            for ch in range(wav.shape[1]):
                h, drr_db, rt60 = _measure_real_rir(wav[:, ch], sr)
                if len(h) == 0 or rt60 < 0.08:
                    continue
                padded = np.zeros(max_len, dtype=np.float32)
                L = min(len(h), max_len)
                padded[:L] = h[:L]
                if drr_db >= 7.5:
                    real_near.append(padded)
                elif 0.0 <= drr_db <= 5.0 and 0.14 <= rt60 <= 0.45:
                    real_med.append(padded)
                elif drr_db <= 0.0 and rt60 >= 0.25:
                    real_far.append(padded)

    save_dict = {
        "near": np.stack(near),
        "med": np.stack(med),
        "far": np.stack(far),
        "real_near": np.stack(real_near) if real_near else np.stack(near[:16]),
        "real_med": np.stack(real_med) if real_med else np.stack(med[:16]),
        "real_far": np.stack(real_far) if real_far else np.stack(far[:16]),
        "sr": sr,
    }
    np.savez_compressed(out, **save_dict)
    print(
        f"[rir_v8] saved {out}: near={len(near)} med={len(med)} far={len(far)} | "
        f"real_near={len(real_near)} real_med={len(real_med)} real_far={len(real_far)}",
        flush=True,
    )


def build_rir_bank_v7(
    out: str,
    n_near: int = 800,
    n_med: int = 2000,
    n_far: int = 2400,
    sr: int = 16000,
    max_seconds: float = 1.0,
    seed: int = 701,
    real_rir_dirs: tp.Optional[tp.Sequence[str]] = None,
) -> None:
    """Build v7 RIR bank: real SLR28 pools + 60% 3-band damped rooms + 40% broadband hard-walled rooms."""
    from nearfield_data_v6 import _measure_real_rir

    rng = np.random.default_rng(seed)
    max_len = int(sr * max_seconds)
    near, med, far = [], [], []
    real_near, real_med, real_far = [], [], []

    for i in range(n_near):
        rt60 = float(rng.uniform(0.08, 0.80))
        drr = float(rng.uniform(10.0, 25.0))
        near.append(make_calibrated_rir_v6(rng, sr, rt60, drr, max_len, style="image" if i % 2 == 0 else "diffuse"))

    for i in range(n_med):
        rt60 = float(rng.uniform(0.15, 0.35))
        drr = float(rng.uniform(0.0, 5.5))
        if rng.random() < 0.40:
            med.append(make_broadband_diffuse_rir(rng, sr, rt60, drr, max_len))
        else:
            med.append(make_calibrated_rir_v6(rng, sr, rt60, drr, max_len, style="image" if i % 2 == 0 else "diffuse"))

    for i in range(n_far):
        rt60 = float(rng.uniform(0.30, 1.30))
        drr = float(rng.uniform(-14.0, 0.0))
        if rng.random() < 0.30:
            far.append(make_broadband_diffuse_rir(rng, sr, rt60, drr, max_len))
        else:
            far.append(make_calibrated_rir_v6(rng, sr, rt60, drr, max_len, style="image" if i % 2 == 0 else "diffuse"))

    if real_rir_dirs:
        for path in list_audio(real_rir_dirs):
            try:
                wav, r = sf.read(path, dtype="float32", always_2d=True)
            except Exception:
                continue
            if r != sr:
                continue
            for ch in range(wav.shape[1]):
                h, drr_db, rt60 = _measure_real_rir(wav[:, ch], sr)
                if len(h) == 0 or rt60 < 0.08:
                    continue
                padded = np.zeros(max_len, dtype=np.float32)
                L = min(len(h), max_len)
                padded[:L] = h[:L]
                if drr_db >= 10.0:
                    real_near.append(padded)
                elif 0.0 <= drr_db <= 5.5 and 0.14 <= rt60 <= 0.45:
                    real_med.append(padded)
                elif drr_db <= 0.0 and rt60 >= 0.25:
                    real_far.append(padded)

    save_dict = {
        "near": np.stack(near),
        "med": np.stack(med),
        "far": np.stack(far),
        "real_near": np.stack(real_near) if real_near else np.stack(near[:16]),
        "real_med": np.stack(real_med) if real_med else np.stack(med[:16]),
        "real_far": np.stack(real_far) if real_far else np.stack(far[:16]),
        "sr": sr,
    }
    np.savez_compressed(out, **save_dict)
    print(
        f"[rir_v7] saved {out}: near={len(near)} med={len(med)} far={len(far)} | "
        f"real_near={len(real_near)} real_med={len(real_med)} real_far={len(real_far)}",
        flush=True,
    )
from nearfield_losses_v6 import (
    ROLE_DRY,
    ROLE_FAR_ONLY,
    ROLE_MED_ONLY,
    ROLE_NEAR_NOISE,
    ROLE_NEAR_RIR,
    ROLE_NOISE_ONLY,
    ROLE_OVERLAP,
    ROLE_TRANSITION,
)


@dataclasses.dataclass
class NearFieldV7Config:
    sr: int = 16000
    segment: int = 131072  # 512 * 256 = 8.192 s

    # Role probabilities (sum = 1.0)
    p_dry: float = 0.14
    p_near_rir: float = 0.06
    p_overlap: float = 0.38
    p_ov_noise: float = 0.12
    p_near_noise: float = 0.18
    p_med_only: float = 0.05
    p_far_only: float = 0.05
    p_noise_only: float = 0.02
    p_transition: float = 0.00

    # Clean corpus sampling weights (45% ZH studio AISHELL-3, 55% EN studio VCTK + LibriTTS-R)
    zh_corpus_prob: float = 0.45

    # Clean band-limited acoustic augmentations
    pitch_speed_prob: float = 0.25
    pitch_speed_range: tp.Tuple[float, float] = (0.90, 1.15)
    high_f0_prob: float = 0.38
    high_f0_range: tp.Tuple[float, float] = (1.18, 1.72)
    mic_eq_prob: float = 0.35
    overlap_near_rir_prob: float = 0.20
    partial_activity_prob: float = 0.25
    same_corpus_overlap_prob: float = 0.35
    same_speaker_overlap_prob: float = 0.12
    med_rir_prob_overlap: float = 0.35
    two_far_prob: float = 0.08
    real_rir_prob: float = 0.42
    room_tone_prob: float = 0.40

    # Suppression targets carried by transition clips
    trans_med_target_db: float = 30.0
    trans_far_target_db: float = 52.0

    # SIR / SNR / Level ranges
    hard_sir_prob: float = 0.70
    hard_sir_db: tp.Tuple[float, float] = (-3.0, 4.5)
    easy_sir_db: tp.Tuple[float, float] = (4.5, 14.0)
    very_hard_sir_db: tp.Tuple[float, float] = (-7.0, -3.0)
    synth_noise_prob: float = 0.40
    noise_reverb_prob: float = 0.38
    snr_db: tp.Tuple[float, float] = (2.0, 26.0)
    snr_overlap_db: tp.Tuple[float, float] = (6.0, 24.0)
    main_level_dbfs: tp.Tuple[float, float] = (-30.0, -12.0)
    wide_level_dbfs: tp.Tuple[float, float] = (-42.0, -8.0)
    activity_db: float = -40.0

    @classmethod
    def for_stage(cls, stage: int, segment: int = 131072) -> "NearFieldV7Config":
        if stage == 1:
            return cls(
                segment=segment,
                p_dry=0.14, p_near_rir=0.06,
                p_overlap=0.38, p_ov_noise=0.12,
                p_near_noise=0.18,
                p_med_only=0.05, p_far_only=0.05, p_noise_only=0.02,
                p_transition=0.00,
            )
        if stage == 2:
            return cls(
                segment=segment,
                p_dry=0.12, p_near_rir=0.04,
                p_overlap=0.30, p_ov_noise=0.10,
                p_near_noise=0.14,
                p_med_only=0.05, p_far_only=0.05, p_noise_only=0.02,
                p_transition=0.18,
                trans_med_target_db=32.0,
                trans_far_target_db=52.0,
            )
        raise ValueError(f"Unsupported stage={stage} (expected 1 or 2)")


def _bandlimited_resample(x: np.ndarray, up: int, down: int) -> np.ndarray:
    if up == down or len(x) < 32:
        return x.astype(np.float32, copy=False)
    return resample_poly(x.astype(np.float32, copy=False), up, down).astype(np.float32)


def _load_slice_clean(path: str, sr: int, max_len: int, rng: random.Random) -> np.ndarray:
    try:
        info = sf.info(path)
        n_frames = info.frames
        r_file = info.samplerate
        if n_frames <= 0 or r_file <= 0:
            return np.zeros(0, dtype=np.float32)
        read_len = int(math.ceil(max_len * (r_file / float(sr)))) + 64
        if n_frames > read_len:
            start = rng.randint(0, n_frames - read_len)
            x, r = sf.read(path, start=start, frames=read_len, dtype="float32", always_2d=True)
        else:
            x, r = sf.read(path, dtype="float32", always_2d=True)
        x = x.mean(axis=1)
        if r != sr:
            g = math.gcd(sr, r)
            up, down = sr // g, r // g
            if up > 1000 or down > 1000:
                fr = Fraction(sr, r).limit_denominator(256)
                up, down = fr.numerator, fr.denominator
            x = _bandlimited_resample(x, up, down)
        return x[:max_len] if len(x) > max_len else x
    except Exception:
        return np.zeros(0, dtype=np.float32)


def _resample_speed_clean(x: np.ndarray, factor: float) -> np.ndarray:
    """Anti-aliased speed/pitch scaling using rational polyphase FIR filtering."""
    if abs(factor - 1.0) < 0.015 or len(x) < 128:
        return x
    # Target length is len(x) / factor -> resample ratio = 1 / factor
    fr = Fraction(1.0 / float(factor)).limit_denominator(32)
    return _bandlimited_resample(x, fr.numerator, fr.denominator)


def _apply_shared_mic_eq(
    noisy: np.ndarray, clean: np.ndarray, sr: int, rng: random.Random
) -> tp.Tuple[np.ndarray, np.ndarray]:
    """Apply ONE identical linear microphone transfer function to BOTH noisy and clean."""
    if len(noisy) < 256:
        return noisy, clean
    y_n = noisy.astype(np.float32)
    y_c = clean.astype(np.float32)
    has_c = float(np.max(np.abs(y_c))) > 1e-7
    if rng.random() < 0.75:
        fc = rng.uniform(80.0, 300.0)
        sos = butter(rng.choice([2, 3]), fc / (sr * 0.5), btype="high", output="sos")
        y_n = sosfilt(sos, y_n).astype(np.float32)
        if has_c:
            y_c = sosfilt(sos, y_c).astype(np.float32)
    if rng.random() < 0.35:
        fc = rng.uniform(5500.0, 7600.0)
        sos = butter(2, fc / (sr * 0.5), btype="low", output="sos")
        y_n = sosfilt(sos, y_n).astype(np.float32)
        if has_c:
            y_c = sosfilt(sos, y_c).astype(np.float32)
    if rng.random() < 0.65:
        tilt = rng.uniform(-3.0, 3.0)
        fr = np.fft.rfftfreq(len(y_n), d=1.0 / sr)
        gain = 10.0 ** (np.clip(tilt * np.log2(np.maximum(fr, 120.0) / 1000.0), -7.0, 7.0) / 20.0)
        y_n = np.fft.irfft(np.fft.rfft(y_n) * gain, n=len(y_n)).astype(np.float32)
        if has_c:
            y_c = np.fft.irfft(np.fft.rfft(y_c) * gain, n=len(y_c)).astype(np.float32)
    return y_n, y_c


class NearFieldV7Dataset(data.Dataset):
    """Studio-clean, anti-aliased, physically realistic near-field training dataset."""

    def __init__(
        self,
        speech_dirs: tp.Sequence[str],
        noise_dirs: tp.Sequence[str],
        rir_path: str,
        cfg: NearFieldV7Config,
        length: int = 8192,
        mode: str = "train",
        seed: int = 0,
    ):
        self.cfg = cfg
        self.length = int(length)
        self.mode = mode
        self.base_seed = int(seed)

        # Safety guard: NEVER allow fleurs_ja_train into clean speech dirs
        clean_dirs = [d for d in speech_dirs if "fleurs" not in Path(d).name.lower()]
        self.spks = group_by_speaker(clean_dirs, mode=mode)
        self.spk_ids = sorted(self.spks.keys())
        if not self.spk_ids:
            raise RuntimeError(f"No studio-clean speech files found in {clean_dirs} for mode={mode}")

        self.lang_spks: tp.Dict[str, tp.List[str]] = {"zh": [], "en": []}
        self.corpus_spks: tp.Dict[str, tp.List[str]] = {}
        for sid in self.spk_ids:
            tag = sid.split("/")[0]
            self.corpus_spks.setdefault(tag, []).append(sid)
            if "aishell" in tag:
                self.lang_spks["zh"].append(sid)
            else:
                self.lang_spks["en"].append(sid)

        self.noise_files = list_audio(noise_dirs)
        if not self.noise_files:
            raise RuntimeError(f"No noise files found in {noise_dirs}")

        rir_npz = np.load(rir_path)
        self.near_rirs = rir_npz["near"]
        self.med_rirs = rir_npz["med"]
        self.far_rirs = rir_npz["far"]
        self.real_near_rirs = rir_npz["real_near"] if "real_near" in rir_npz else self.near_rirs
        self.real_med_rirs = rir_npz["real_med"] if "real_med" in rir_npz else self.med_rirs
        self.real_far_rirs = rir_npz["real_far"] if "real_far" in rir_npz else self.far_rirs

        self._role_probs = [
            (ROLE_DRY, cfg.p_dry),
            (ROLE_NEAR_RIR, cfg.p_near_rir),
            (ROLE_OVERLAP, cfg.p_overlap),
            (ROLE_NEAR_NOISE, cfg.p_near_noise),
            (ROLE_MED_ONLY, cfg.p_med_only),
            (ROLE_FAR_ONLY, cfg.p_far_only),
            (ROLE_NOISE_ONLY, cfg.p_noise_only),
            (ROLE_TRANSITION, cfg.p_transition),
            (-1, cfg.p_ov_noise),
        ]
        s_p = sum(p for _, p in self._role_probs)
        self._role_cdf = []
        acc = 0.0
        for r, p in self._role_probs:
            if p <= 0:
                continue
            acc += p / s_p
            self._role_cdf.append((acc, r))

        print(
            f"[NearFieldV7Dataset:{mode}] clean_spks={len(self.spk_ids)} "
            f"(zh={len(self.lang_spks['zh'])} en={len(self.lang_spks['en'])}, zero fleurs) "
            f"noises={len(self.noise_files)} p_trans={cfg.p_transition:.2f} "
            f"rirs(med={len(self.med_rirs)}+{len(self.real_med_rirs)}real, "
            f"far={len(self.far_rirs)}+{len(self.real_far_rirs)}real)",
            flush=True,
        )

    def __len__(self) -> int:
        return self.length

    def _pick_speaker(self, rng: random.Random, prefer_corpus: tp.Optional[str] = None, exclude: tp.Optional[str] = None) -> str:
        if prefer_corpus and prefer_corpus in self.corpus_spks and len(self.corpus_spks[prefer_corpus]) > 1:
            pool = self.corpus_spks[prefer_corpus]
        else:
            if rng.random() < self.cfg.zh_corpus_prob and self.lang_spks["zh"]:
                pool = self.lang_spks["zh"]
            elif self.lang_spks["en"]:
                pool = self.lang_spks["en"]
            else:
                pool = self.spk_ids
        sid = rng.choice(pool)
        if exclude is not None and sid == exclude and len(pool) > 1:
            sid = rng.choice(pool)
        return sid

    def _sample_speaker_stream(self, spk_id: str, need_len: int, rng: random.Random, speed: float = 1.0) -> np.ndarray:
        files = self.spks[spk_id]
        parts = []
        tot = 0
        raw_need = int(need_len * max(speed, 1.0)) + self.cfg.sr // 2
        tries = 0
        while tot < raw_need and tries < 24:
            tries += 1
            f = rng.choice(files)
            x = _load_slice_clean(f, self.cfg.sr, raw_need - tot + self.cfg.sr // 2, rng)
            if len(x) < 1600:
                continue
            win = 320
            nw = len(x) // win
            if nw > 2:
                e = np.sqrt(np.mean(x[: nw * win].reshape(nw, win) ** 2, axis=1) + 1e-12)
                idx = np.where(e > 0.03 * float(e.max()))[0]
                if len(idx):
                    x = x[idx[0] * win : (idx[-1] + 1) * win]
            if len(x) < 1600:
                continue
            x = x / (active_rms(x, self.cfg.sr, self.cfg.activity_db) + 1e-7)
            parts.append(x)
            tot += len(x)
            if tot < raw_need:
                gap = np.zeros(int(rng.uniform(0.05, 0.25) * self.cfg.sr), dtype=np.float32)
                parts.append(gap)
                tot += len(gap)
        if not parts:
            return np.zeros(need_len, dtype=np.float32)
        out = np.concatenate(parts)
        if abs(speed - 1.0) >= 0.015:
            out = _resample_speed_clean(out, speed)
        if len(out) < need_len:
            out = np.pad(out, (0, need_len - len(out)))
        elif len(out) > need_len:
            if rng.random() < 0.55:
                out = out[:need_len]
            else:
                st = rng.randint(0, len(out) - need_len)
                out = out[st : st + need_len]
        return out.astype(np.float32)

    def _sample_noise(self, need_len: int, rng: random.Random, np_rng: np.random.Generator) -> np.ndarray:
        if rng.random() < self.cfg.synth_noise_prob:
            w = np_rng.standard_normal(need_len).astype(np.float32)
            # Include pure white (0.0) explicitly at high rate + colored (pink/brown/hiss)
            alpha = float(rng.choice([0.0, 0.0, 0.25, 0.5, 0.8, 1.0, 1.2]))
            if alpha > 0:
                sp = np.fft.rfft(w)
                fr = np.fft.rfftfreq(need_len)
                fr[0] = 1.0
                sp /= fr ** alpha
                sp[0] = 0.0
                w = np.fft.irfft(sp, n=need_len).astype(np.float32)
            return w / (rms(w) + 1e-7)

        f = rng.choice(self.noise_files)
        x = _load_slice_clean(f, self.cfg.sr, need_len, rng)
        if len(x) < 1600:
            x = np_rng.standard_normal(need_len).astype(np.float32)
        if len(x) < need_len:
            x = np.tile(x, int(np.ceil(need_len / len(x))))[:need_len]
        else:
            x = x[:need_len]
        return (x / (rms(x) + 1e-7)).astype(np.float32)

    def _pick_rir(self, pool: str, rng: random.Random) -> np.ndarray:
        use_real = rng.random() < self.cfg.real_rir_prob
        if pool == "near":
            arr = self.real_near_rirs if (use_real and len(self.real_near_rirs) > 0) else self.near_rirs
        elif pool == "med":
            arr = self.real_med_rirs if (use_real and len(self.real_med_rirs) > 0) else self.med_rirs
        else:
            arr = self.real_far_rirs if (use_real and len(self.real_far_rirs) > 0) else self.far_rirs
        return arr[rng.randrange(len(arr))]

    def _convolve_preroll(self, spk_id: str, seg_len: int, rir: np.ndarray, rng: random.Random, speed: float) -> np.ndarray:
        preroll = int(0.6 * self.cfg.sr)
        raw = self._sample_speaker_stream(spk_id, seg_len + preroll, rng, speed=speed)
        y = oaconvolve(raw, rir, mode="full")[preroll : preroll + seg_len].astype(np.float32)
        return y / (active_rms(y, self.cfg.sr, self.cfg.activity_db) + 1e-7)

    def _maybe_add_room_tone(self, sig: np.ndarray, rng: random.Random, np_rng: np.random.Generator) -> np.ndarray:
        if rng.random() >= self.cfg.room_tone_prob:
            return sig
        ns = self._sample_noise(len(sig), rng, np_rng)
        snr_rt = rng.uniform(28.0, 46.0)
        return sig + ns * (10.0 ** (-snr_rt / 20.0))

    def _scale_to_dbfs(self, x: np.ndarray, dbfs: float) -> np.ndarray:
        r = active_rms(x, self.cfg.sr, self.cfg.activity_db)
        if r < 1e-7:
            return x
        return (x * ((10.0 ** (dbfs / 20.0)) / r)).astype(np.float32)

    def _choose_speed(self, rng: random.Random) -> tp.Tuple[float, bool]:
        if rng.random() < self.cfg.high_f0_prob:
            return rng.uniform(*self.cfg.high_f0_range), True
        if rng.random() < self.cfg.pitch_speed_prob:
            return rng.uniform(*self.cfg.pitch_speed_range), False
        return 1.0, False

    def _sample_sir(self, rng: random.Random) -> float:
        u = rng.random()
        if u < self.cfg.hard_sir_prob:
            return rng.uniform(*self.cfg.hard_sir_db)
        if u < self.cfg.hard_sir_prob + 0.12:
            return rng.uniform(*self.cfg.very_hard_sir_db)
        return rng.uniform(*self.cfg.easy_sir_db)

    def _mark_onset(self, mask: np.ndarray, t0: int) -> None:
        L = len(mask)
        # Dual-window onset weighting: 2.0 on first 128 ms, 1.0 on 128..512 ms
        e_fast = min(L, t0 + 2048)
        e_slow = min(L, t0 + 8192)
        mask[t0:e_slow] = np.maximum(mask[t0:e_slow], 1.0)
        mask[t0:e_fast] = 2.0

    def _build_transition(
        self,
        rng: random.Random,
        np_rng: np.random.Generator,
        speed: float,
        main_dbfs: float,
    ) -> tp.Tuple[np.ndarray, np.ndarray, np.ndarray, float]:
        """Physically realistic transition synthesis: gate source speech BEFORE RIR convolution."""
        L = self.cfg.segment
        sr = self.cfg.sr
        onset_mask = np.zeros(L, dtype=np.float32)
        noisy = np.zeros(L, dtype=np.float32)
        clean = np.zeros(L, dtype=np.float32)

        t_type = rng.choices(["T1", "T2", "T3", "T4", "T5", "T6"], weights=[0.18, 0.28, 0.20, 0.14, 0.14, 0.06])[0]
        use_med = rng.random() < 0.30
        rir_pool = "med" if use_med else "far"
        trans_tgt_db = self.cfg.trans_med_target_db if use_med else self.cfg.trans_far_target_db

        spk_me = self._pick_speaker(rng)
        spk_oth = self._pick_speaker(rng, exclude=spk_me)
        me_dry = self._sample_speaker_stream(spk_me, L, rng, speed=speed)
        use_near_rir = rng.random() < 0.18
        near_rir = self._pick_rir("near", rng) if use_near_rir else None

        oth_dry = self._sample_speaker_stream(spk_oth, L, rng, speed=speed)
        far_rir = self._pick_rir(rir_pool, rng)
        far_dbfs = main_dbfs - rng.uniform(-1.0, 5.0)

        def render_me(dry_gated: np.ndarray) -> np.ndarray:
            sig = oaconvolve(dry_gated, near_rir, mode="full")[:L].astype(np.float32) if near_rir is not None else dry_gated
            return self._scale_to_dbfs(sig, main_dbfs)

        def render_far_gated(dry_gated: np.ndarray, target_dbfs: float) -> np.ndarray:
            sig = oaconvolve(dry_gated, far_rir, mode="full")[:L].astype(np.float32)
            sig = self._scale_to_dbfs(sig, target_dbfs)
            return sig

        if t_type == "T1":
            # sil(1.0..3.5s) -> physically convolved far/med onset
            t0 = int(rng.uniform(1.0, 3.5) * sr)
            g_oth = np.zeros(L, dtype=np.float32)
            g_oth[t0:] = oth_dry[: L - t0]
            far = render_far_gated(g_oth, far_dbfs)
            noisy = far
            self._mark_onset(onset_mask, t0)
        elif t_type == "T2":
            # me(1.4..2.8s) -> sil(0.8..3.5s) -> physically convolved far/med onset (tsukuyomi room mode)
            t_me = int(rng.uniform(1.4, 2.8) * sr)
            t_sil = int(rng.uniform(0.8, 3.5) * sr)
            t_far = min(L - int(1.6 * sr), t_me + t_sil)
            g_me = np.zeros(L, dtype=np.float32)
            g_me[:t_me] = me_dry[:t_me]
            me_seg = render_me(g_me)
            g_oth = np.zeros(L, dtype=np.float32)
            g_oth[t_far:] = oth_dry[: L - t_far]
            far_seg = render_far_gated(g_oth, far_dbfs)
            clean = me_seg
            noisy = me_seg + far_seg
            self._mark_onset(onset_mask, t_far)
        elif t_type == "T3":
            # me(2.0..4.0s) -> 0..0.25s gap -> physically convolved far/med (ts right after me)
            t_me = int(rng.uniform(2.0, 4.0) * sr)
            gap = 0 if rng.random() < 0.70 else int(rng.uniform(0.05, 0.25) * sr)
            t_far = min(L - int(1.6 * sr), t_me + gap)
            g_me = np.zeros(L, dtype=np.float32)
            g_me[:t_me] = me_dry[:t_me]
            me_seg = render_me(g_me)
            g_oth = np.zeros(L, dtype=np.float32)
            g_oth[t_far:] = oth_dry[: L - t_far]
            far_seg = render_far_gated(g_oth, far_dbfs)
            clean = me_seg
            noisy = me_seg + far_seg
            self._mark_onset(onset_mask, t_far)
        elif t_type == "T4":
            # far/med(1.8..4.0s, with preroll) -> 0s gap -> me(rest) [instant wake-up from suppression]
            t0 = int(rng.uniform(1.8, 4.0) * sr)
            preroll = int(0.6 * sr)
            oth_pre = self._sample_speaker_stream(spk_oth, t0 + preroll, rng, speed=speed)
            g_oth_full = np.zeros(L + preroll, dtype=np.float32)
            g_oth_full[: t0 + preroll] = oth_pre
            far_full = oaconvolve(g_oth_full, far_rir, mode="full")[preroll : preroll + L].astype(np.float32)
            far_seg = self._scale_to_dbfs(far_full, far_dbfs)
            g_me = np.zeros(L, dtype=np.float32)
            g_me[t0:] = me_dry[: L - t0]
            me_seg = render_me(g_me)
            clean = me_seg
            noisy = far_seg + me_seg
            self._mark_onset(onset_mask, t0)
        elif t_type == "T5":
            # overlap(2.2..4.2s) -> me stops, far/med continues seamlessly (with natural reverb!)
            t0 = int(rng.uniform(2.2, 4.2) * sr)
            sir = self._sample_sir(rng)
            far_raw = self._convolve_preroll(spk_oth, L, far_rir, rng, speed=speed)
            far_seg = self._scale_to_dbfs(far_raw, main_dbfs - sir)
            g_me = np.zeros(L, dtype=np.float32)
            g_me[:t0] = me_dry[:t0]
            me_seg = render_me(g_me)
            clean = me_seg
            noisy = me_seg + far_seg
            self._mark_onset(onset_mask, t0)
        else:
            # T6: sil(1.0..3.0s) -> me(rest)
            t0 = int(rng.uniform(1.0, 3.0) * sr)
            g_me = np.zeros(L, dtype=np.float32)
            g_me[t0:] = me_dry[: L - t0]
            me_seg = render_me(g_me)
            clean = me_seg
            noisy = me_seg
            self._mark_onset(onset_mask, t0)

        # Optional continuous low-level room floor across clip on T1..T5 (matches real rooms!)
        if t_type != "T6" and rng.random() < 0.30:
            ns = self._sample_noise(L, rng, np_rng)
            rt_dbfs = main_dbfs - rng.uniform(34.0, 48.0)
            noisy = noisy + ns * (10.0 ** (rt_dbfs / 20.0))

        return noisy, clean, onset_mask, trans_tgt_db

    def __getitem__(self, idx: int):
        if self.mode == "valid":
            seed = self.base_seed + idx * 10007
            rng = random.Random(seed)
            np_rng = np.random.default_rng(seed)
        else:
            rng = random.Random(torch.randint(0, 2**31 - 1, (1,)).item())
            np_rng = np.random.default_rng(rng.randrange(2**31 - 1))

        u = rng.random()
        role_code = ROLE_OVERLAP
        for c, r in self._role_cdf:
            if u <= c:
                role_code = r
                break

        L = self.cfg.segment
        sr = self.cfg.sr
        speed, is_hif0 = self._choose_speed(rng)
        main_dbfs = rng.uniform(*self.cfg.wide_level_dbfs) if rng.random() < 0.25 else rng.uniform(*self.cfg.main_level_dbfs)
        onset_mask = np.zeros(L, dtype=np.float32)
        trans_tgt_db = self.cfg.trans_far_target_db

        if role_code == ROLE_TRANSITION:
            noisy, clean, onset_mask, trans_tgt_db = self._build_transition(rng, np_rng, speed, main_dbfs)
            role = ROLE_TRANSITION
        elif role_code == ROLE_DRY:
            spk = self._pick_speaker(rng)
            x = self._sample_speaker_stream(spk, L, rng, speed=speed)
            clean = self._scale_to_dbfs(x, main_dbfs)
            noisy = clean.copy()
            role = ROLE_DRY
        elif role_code == ROLE_NEAR_RIR:
            spk = self._pick_speaker(rng)
            rir = self._pick_rir("near", rng)
            x = self._convolve_preroll(spk, L, rir, rng, speed=speed)
            clean = self._scale_to_dbfs(x, main_dbfs)
            noisy = clean.copy()
            role = ROLE_NEAR_RIR
        elif role_code == ROLE_NEAR_NOISE:
            spk = self._pick_speaker(rng)
            x = self._sample_speaker_stream(spk, L, rng, speed=speed)
            clean = self._scale_to_dbfs(x, main_dbfs)
            ns = self._sample_noise(L, rng, np_rng)
            if rng.random() < self.cfg.noise_reverb_prob:
                ns = oaconvolve(ns, self._pick_rir("far", rng), mode="full")[:L].astype(np.float32)
            snr = rng.uniform(*self.cfg.snr_db)
            ns = self._scale_to_dbfs(ns, main_dbfs - snr)
            noisy = clean + ns
            role = ROLE_NEAR_NOISE
        elif role_code in (ROLE_MED_ONLY, ROLE_FAR_ONLY):
            spk = self._pick_speaker(rng)
            pool = "med" if role_code == ROLE_MED_ONLY else "far"
            rir = self._pick_rir(pool, rng)
            if rng.random() < 0.50:
                # Zero-preroll cold-start room onset from t=0 (matches real mic startup & cold-start eval!)
                raw = self._sample_speaker_stream(spk, L, rng, speed=speed)
                x = oaconvolve(raw, rir, mode="full")[:L].astype(np.float32)
                x = x / (active_rms(x, self.cfg.sr, self.cfg.activity_db) + 1e-7)
            else:
                x = self._convolve_preroll(spk, L, rir, rng, speed=speed)
            x = self._maybe_add_room_tone(x, rng, np_rng)
            noisy = self._scale_to_dbfs(x, main_dbfs)
            clean = np.zeros(L, dtype=np.float32)
            role = role_code
        elif role_code == ROLE_NOISE_ONLY:
            ns = self._sample_noise(L, rng, np_rng)
            if rng.random() < 0.5:
                ns = oaconvolve(ns, self._pick_rir("far", rng), mode="full")[:L].astype(np.float32)
            noisy = self._scale_to_dbfs(ns, main_dbfs)
            clean = np.zeros(L, dtype=np.float32)
            role = ROLE_NOISE_ONLY
        else:
            add_noise = role_code == -1
            spk_me = self._pick_speaker(rng)
            tag_me = spk_me.split("/")[0]
            if rng.random() < self.cfg.same_speaker_overlap_prob:
                spk_oth = spk_me
            elif rng.random() < self.cfg.same_corpus_overlap_prob:
                spk_oth = self._pick_speaker(rng, prefer_corpus=tag_me, exclude=spk_me)
            else:
                spk_oth = self._pick_speaker(rng, exclude=spk_me)

            if rng.random() < self.cfg.overlap_near_rir_prob:
                me_raw = self._convolve_preroll(spk_me, L, self._pick_rir("near", rng), rng, speed=speed)
            else:
                me_raw = self._sample_speaker_stream(spk_me, L, rng, speed=speed)
            clean = self._scale_to_dbfs(me_raw, main_dbfs)

            if rng.random() < self.cfg.partial_activity_prob:
                if rng.random() < 0.5:
                    t_cut = int(rng.uniform(0.5, 2.2) * sr)
                    clean[:t_cut] = 0.0
                else:
                    t_cut = int(rng.uniform(L * 0.5 / sr, L * 0.85 / sr) * sr)
                    clean[t_cut:] = 0.0

            oth_speed = (
                speed * rng.uniform(0.95, 1.05)
                if is_hif0
                else (rng.uniform(*self.cfg.pitch_speed_range) if rng.random() < self.cfg.pitch_speed_prob else 1.0)
            )
            pool = "med" if rng.random() < self.cfg.med_rir_prob_overlap else "far"
            rir_i = self._pick_rir(pool, rng)
            if rng.random() < 0.40:
                raw_i = self._sample_speaker_stream(spk_oth, L, rng, speed=oth_speed)
                interf = oaconvolve(raw_i, rir_i, mode="full")[:L].astype(np.float32)
                interf = interf / (active_rms(interf, self.cfg.sr, self.cfg.activity_db) + 1e-7)
            else:
                interf = self._convolve_preroll(spk_oth, L, rir_i, rng, speed=oth_speed)
            if rng.random() < self.cfg.two_far_prob:
                spk2 = self._pick_speaker(rng, exclude=spk_me)
                interf2 = self._convolve_preroll(spk2, L, self._pick_rir("far", rng), rng, speed=oth_speed)
                interf = interf + interf2 * rng.uniform(0.4, 0.9)
            interf = self._maybe_add_room_tone(interf, rng, np_rng)
            sir = self._sample_sir(rng)
            interf = self._scale_to_dbfs(interf, main_dbfs - sir)
            noisy = clean + interf

            if add_noise:
                ns = self._sample_noise(L, rng, np_rng)
                snr = rng.uniform(*self.cfg.snr_overlap_db)
                noisy = noisy + self._scale_to_dbfs(ns, main_dbfs - snr)
            role = ROLE_OVERLAP

        # Physically consistent shared microphone transfer function (IDENTICAL on noisy and clean!)
        if rng.random() < self.cfg.mic_eq_prob:
            noisy, clean = _apply_shared_mic_eq(noisy, clean, sr, rng)

        pk = max(float(np.abs(noisy).max()), float(np.abs(clean).max()), 1e-6)
        if pk > 0.95:
            sc = 0.95 / pk
            noisy = noisy * sc
            clean = clean * sc

        return (
            torch.from_numpy(noisy.astype(np.float32)),
            torch.from_numpy(clean.astype(np.float32)),
            torch.tensor(role, dtype=torch.long),
            torch.from_numpy(onset_mask.astype(np.float32)),
            torch.tensor(trans_tgt_db, dtype=torch.float32),
        )
