"""v6 Near-Field Training Data Synthesis: Multi-lingual, Real-Room-Realistic, and Transition-Aware.

Key improvements over v4:
1. 8.192 s sequences (512 * 256) matching long streaming contexts and full multi-segment transitions.
2. Balanced multi-lingual commercial speech sampling (AISHELL-3 ZH, VCTK EN, LibriTTS-R train-clean-100 EN,
   FLEURS ja_jp train JA) with strict speaker-level 95/5 train/val split.
3. Dedicated ROLE_TRANSITION (16% of batches) covering all 6 temporal boundaries:
   - T1: sil(1..3.5s) -> far/med (cold-start suppression)
   - T2: me(1.5..2.8s) -> sil(1.2..3.5s) -> far/med (exact post-silence cold-start suppression)
   - T3: me(2.0..3.5s) -> 0s -> far/med (immediate turn-taking suppression)
   - T4: far/med(1.8..3.5s) -> 0s -> me (instant wake-up from suppression)
   - T5: overlap(2.2..3.8s) -> far/med tail (instant release after user stops)
   - T6: sil(1.0..3.0s) -> me (clean wake-up from silence)
   Each transition clip returns an exact `onset_mask` (1.0 on the first 0.512 s after boundary)
   so v6 loss enforces instant suppression and wake-up.
4. Real-room realism:
   - Builds `rir_v6.npz` preserving separate real OpenSLR SLR28 pools (sampled at 40% probability)
     plus 3-band frequency-dependent synthetic RIRs with realistic air absorption and early reflections.
   - Adds realistic low-level ambient room tone (-28..-46 dB rel far speech) to 40% of far/med clips
     for strong generalization to genuine distant-mic room recordings (e.g. AMI SDM).
5. Unseen microphone preservation: 35% of samples apply realistic random headset/condenser/dynamic EQ
   consistently to target near speech (`clean = me_eq`) and interference.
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

AUDIO_EXTS = (".wav", ".flac", ".WAV", ".FLAC")
SPEED_OF_SOUND = 343.0


@dataclasses.dataclass
class NearFieldV6Config:
    sr: int = 16000
    segment: int = 131072  # 512 * 256 = 8.192 s
    # Eight role probabilities (sum = 1.0)
    p_dry: float = 0.12
    p_near_rir: float = 0.05
    p_overlap: float = 0.42
    p_ov_noise: float = 0.07
    p_near_noise: float = 0.07
    p_med_only: float = 0.05
    p_far_only: float = 0.05
    p_noise_only: float = 0.01
    p_transition: float = 0.16

    # Corpus sampling weights (balances JA alongside ZH/EN)
    ja_corpus_prob: float = 0.22
    zh_corpus_prob: float = 0.34
    # remaining 0.44 goes to EN (VCTK + LibriTTS-R)

    # Acoustic augmentations (symmetric across roles)
    pitch_speed_prob: float = 0.30
    pitch_speed_range: tp.Tuple[float, float] = (0.90, 1.32)
    high_f0_prob: float = 0.38
    high_f0_range: tp.Tuple[float, float] = (1.18, 1.65)
    mic_eq_prob: float = 0.35
    overlap_near_rir_prob: float = 0.18
    partial_activity_prob: float = 0.25
    same_corpus_overlap_prob: float = 0.35
    same_speaker_overlap_prob: float = 0.15
    med_rir_prob_overlap: float = 0.22
    two_far_prob: float = 0.08
    real_rir_prob: float = 0.40
    room_tone_prob: float = 0.40

    # SIR / SNR / Level ranges
    hard_sir_prob: float = 0.72
    hard_sir_db: tp.Tuple[float, float] = (-3.0, 4.5)
    easy_sir_db: tp.Tuple[float, float] = (4.5, 14.0)
    very_hard_sir_db: tp.Tuple[float, float] = (-7.0, -3.0)
    synth_noise_prob: float = 0.30
    noise_reverb_prob: float = 0.40
    snr_db: tp.Tuple[float, float] = (2.0, 26.0)
    snr_overlap_db: tp.Tuple[float, float] = (6.0, 24.0)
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
    """Group files by speaker with deterministic 95% train / 5% val speaker split."""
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
        is_val = h == 0
        if (mode == "valid" and is_val) or (mode != "valid" and not is_val):
            flist.sort()
            out[spk_id] = flist
    return out


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x)) + 1e-12))


def active_rms(x: np.ndarray, sr: int, threshold_db: float = -40.0) -> float:
    win = sr // 10
    n = len(x) // win
    if n == 0:
        return rms(x)
    seg = np.sqrt(np.mean(np.square(x[: n * win].reshape(n, win)), axis=1) + 1e-12)
    act = seg > 10 ** (threshold_db / 20.0) * max(float(seg.max()), 1e-9)
    return float(seg[act].mean()) if act.any() else rms(x)


def _multiband_exp_tail(rng: np.random.Generator, sr: int, rt60: float, start: int, length: int) -> np.ndarray:
    """3-band frequency-dependent reverb tail (low decays slower, high decays faster like real rooms)."""
    t = np.arange(length, dtype=np.float64) / sr
    noise = rng.standard_normal(length)
    # Fast 3-band split via moving averages
    k_lo = int(rng.integers(10, 22))
    k_mid = int(rng.integers(3, 7))
    low = np.convolve(noise, np.ones(k_lo) / k_lo, mode="same")
    mid_plus_low = np.convolve(noise, np.ones(k_mid) / k_mid, mode="same")
    mid = mid_plus_low - low
    high = noise - mid_plus_low

    r_lo = float(rng.uniform(1.05, 1.35))
    r_hi = float(rng.uniform(0.35, 0.78))
    tail = (
        low * np.exp(-6.9078 * t / (rt60 * r_lo))
        + mid * np.exp(-6.9078 * t / rt60)
        + high * np.exp(-6.9078 * t / (rt60 * r_hi))
    )
    tail[: max(1, start)] = 0.0
    return tail


def make_calibrated_rir_v6(
    rng: np.random.Generator,
    sr: int,
    rt60: float,
    target_drr_db: float,
    max_len: int,
    style: str = "image",
) -> np.ndarray:
    h_reverb = np.zeros(max_len, dtype=np.float64)
    if style == "image":
        room = np.array([rng.uniform(2.8, 10.5), rng.uniform(2.8, 9.5), rng.uniform(2.4, 4.2)])
        mic = np.array([rng.uniform(0.5, room[0] - 0.5), rng.uniform(0.5, room[1] - 0.5), rng.uniform(0.8, 1.6)])
        d0 = float(rng.uniform(0.08, 0.40) if target_drr_db >= 9.0 else rng.uniform(0.8, 4.8))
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
                # Random sign/wall phase for realistic comb filtering
                sgn = -1.0 if (order % 2 == 1 and rng.random() < 0.3) else 1.0
                h_reverb[k] += sgn * (beta ** order) * d0 / max(d, 1e-3)
        nz_idx = np.where(h_reverb != 0)[0]
        first_refl = int(nz_idx[0]) if len(nz_idx) else int(rng.integers(12, 80))
        tail = _multiband_exp_tail(rng, sr, rt60, first_refl, max_len)
        early_norm = np.sqrt(np.sum(h_reverb ** 2))
        tail_norm = np.sqrt(np.sum(tail ** 2)) + 1e-12
        if early_norm > 1e-9:
            tail_ratio = float(rng.uniform(0.6, 3.2))
            h_reverb = h_reverb + tail * (early_norm * tail_ratio / tail_norm)
        else:
            h_reverb = tail
    else:
        predelay = int(rng.integers(max(8, int(0.0008 * sr)), int(0.015 * sr)))
        h_reverb = _multiband_exp_tail(rng, sr, rt60, predelay, max_len)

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
    direct_win = max(1, int(0.002 * sr))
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


def build_rir_bank_v6(
    out: str,
    n_near: int = 800,
    n_med: int = 1800,
    n_far: int = 2400,
    sr: int = 16000,
    max_seconds: float = 1.0,
    seed: int = 0,
    real_rir_dirs: tp.Optional[tp.Sequence[str]] = None,
) -> None:
    """Build v6 RIR bank with separate real OpenSLR SLR28 pools + 3-band synthetic RIRs."""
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
        med.append(make_calibrated_rir_v6(rng, sr, rt60, drr, max_len, style="image" if i % 2 == 0 else "diffuse"))

    for i in range(n_far):
        rt60 = float(rng.uniform(0.30, 1.30))
        drr = float(rng.uniform(-14.0, 0.0))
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
        f"[rir_v6] saved {out}: near={len(near)} med={len(med)} far={len(far)} | "
        f"real_near={len(real_near)} real_med={len(real_med)} real_far={len(real_far)}",
        flush=True,
    )


def _load_slice(path: str, sr: int, max_len: int, rng: random.Random) -> np.ndarray:
    try:
        info = sf.info(path)
        n_frames = info.frames
        if n_frames <= 0:
            return np.zeros(0, dtype=np.float32)
        if n_frames > max_len:
            start = rng.randint(0, n_frames - max_len)
            x, r = sf.read(path, start=start, frames=max_len, dtype="float32", always_2d=True)
        else:
            x, r = sf.read(path, dtype="float32", always_2d=True)
        x = x.mean(axis=1)
        if r != sr:
            n_out = max(1, int(round(len(x) * sr / r)))
            x = np.interp(np.linspace(0, len(x) - 1, n_out), np.arange(len(x)), x).astype(np.float32)
        return x
    except Exception:
        return np.zeros(0, dtype=np.float32)


def _resample_speed(x: np.ndarray, factor: float) -> np.ndarray:
    if abs(factor - 1.0) < 0.01 or len(x) < 64:
        return x
    n_out = max(64, int(round(len(x) / factor)))
    idx = np.linspace(0.0, len(x) - 1.0, n_out, dtype=np.float64)
    return np.interp(idx, np.arange(len(x), dtype=np.float64), x).astype(np.float32)


def _apply_random_mic_eq(x: np.ndarray, sr: int, rng: random.Random) -> np.ndarray:
    """Realistic headset/condenser/dynamic/lapel microphone coloration."""
    if len(x) < 256:
        return x
    y = x.astype(np.float32)
    # Random HPF (80..320 Hz)
    if rng.random() < 0.75:
        fc = rng.uniform(80.0, 320.0)
        sos = butter(rng.choice([2, 3]), fc / (sr * 0.5), btype="high", output="sos")
        y = sosfilt(sos, y).astype(np.float32)
    # Optional LPF (5200..7600 Hz)
    if rng.random() < 0.45:
        fc = rng.uniform(5200.0, 7600.0)
        sos = butter(2, fc / (sr * 0.5), btype="low", output="sos")
        y = sosfilt(sos, y).astype(np.float32)
    # Optional spectral tilt (-3.5..+3.5 dB/oct)
    if rng.random() < 0.65:
        tilt = rng.uniform(-3.5, 3.5)
        sp = np.fft.rfft(y)
        fr = np.fft.rfftfreq(len(y), d=1.0 / sr)
        gain = 10.0 ** (np.clip(tilt * np.log2(np.maximum(fr, 120.0) / 1000.0), -8.0, 8.0) / 20.0)
        y = np.fft.irfft(sp * gain, n=len(y)).astype(np.float32)
    return y


class NearFieldV6Dataset(data.Dataset):
    """On-the-fly multi-lingual, real-room-realistic, transition-aware near-field dataset."""

    def __init__(
        self,
        speech_dirs: tp.Sequence[str],
        noise_dirs: tp.Sequence[str],
        rir_path: str,
        cfg: NearFieldV6Config,
        length: int = 8192,
        mode: str = "train",
        seed: int = 0,
    ):
        self.cfg = cfg
        self.length = int(length)
        self.mode = mode
        self.base_seed = int(seed)

        self.spks = group_by_speaker(speech_dirs, mode=mode)
        self.spk_ids = sorted(self.spks.keys())
        if not self.spk_ids:
            raise RuntimeError(f"No speech files found in {speech_dirs} for mode={mode}")

        # Group speakers by language tag for balanced multi-lingual sampling
        self.lang_spks: tp.Dict[str, tp.List[str]] = {"ja": [], "zh": [], "en": []}
        self.corpus_spks: tp.Dict[str, tp.List[str]] = {}
        for sid in self.spk_ids:
            tag = sid.split("/")[0]
            self.corpus_spks.setdefault(tag, []).append(sid)
            if "fleurs_ja" in tag:
                self.lang_spks["ja"].append(sid)
            elif "aishell" in tag:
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
            (-1, cfg.p_ov_noise),  # overlap + noise (trained as ROLE_OVERLAP)
        ]
        s_p = sum(p for _, p in self._role_probs)
        self._role_cdf = []
        acc = 0.0
        for r, p in self._role_probs:
            acc += p / s_p
            self._role_cdf.append((acc, r))

        print(
            f"[NearFieldV6Dataset:{mode}] spks={len(self.spk_ids)} "
            f"(ja={len(self.lang_spks['ja'])} zh={len(self.lang_spks['zh'])} en={len(self.lang_spks['en'])}) "
            f"noises={len(self.noise_files)} rirs(med={len(self.med_rirs)}+{len(self.real_med_rirs)}real, "
            f"far={len(self.far_rirs)}+{len(self.real_far_rirs)}real)",
            flush=True,
        )

    def __len__(self) -> int:
        return self.length

    def _pick_speaker(self, rng: random.Random, prefer_corpus: tp.Optional[str] = None, exclude: tp.Optional[str] = None) -> str:
        if prefer_corpus and prefer_corpus in self.corpus_spks and len(self.corpus_spks[prefer_corpus]) > 1:
            pool = self.corpus_spks[prefer_corpus]
        else:
            u = rng.random()
            if u < self.cfg.ja_corpus_prob and self.lang_spks["ja"]:
                pool = self.lang_spks["ja"]
            elif u < self.cfg.ja_corpus_prob + self.cfg.zh_corpus_prob and self.lang_spks["zh"]:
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
        """Assemble coherent speech from one speaker with decoupled start offset."""
        files = self.spks[spk_id]
        parts = []
        tot = 0
        raw_need = int(need_len * max(speed, 1.0)) + self.cfg.sr // 2
        tries = 0
        while tot < raw_need and tries < 24:
            tries += 1
            f = rng.choice(files)
            x = _load_slice(f, self.cfg.sr, raw_need - tot + self.cfg.sr // 2, rng)
            if len(x) < 1600:
                continue
            # Trim extreme leading/trailing dead silence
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
        if abs(speed - 1.0) >= 0.01:
            out = _resample_speed(out, speed)
        if len(out) < need_len:
            out = np.pad(out, (0, need_len - len(out)))
        elif len(out) > need_len:
            # 55% start immediately from active speech, 45% random offset
            if rng.random() < 0.55:
                out = out[:need_len]
            else:
                st = rng.randint(0, len(out) - need_len)
                out = out[st : st + need_len]
        return out.astype(np.float32)

    def _sample_noise(self, need_len: int, rng: random.Random, np_rng: np.random.Generator) -> np.ndarray:
        if rng.random() < self.cfg.synth_noise_prob:
            w = np_rng.standard_normal(need_len).astype(np.float32)
            alpha = float(rng.choice([0.0, 0.35, 0.7, 1.0, 1.2]))
            if alpha > 0:
                sp = np.fft.rfft(w)
                fr = np.fft.rfftfreq(need_len)
                fr[0] = 1.0
                sp /= fr ** alpha
                sp[0] = 0.0
                w = np.fft.irfft(sp, n=need_len).astype(np.float32)
            return w / (rms(w) + 1e-7)

        f = rng.choice(self.noise_files)
        x = _load_slice(f, self.cfg.sr, need_len, rng)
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

    def _maybe_add_room_tone(self, far_sig: np.ndarray, rng: random.Random, np_rng: np.random.Generator) -> np.ndarray:
        if rng.random() >= self.cfg.room_tone_prob:
            return far_sig
        ns = self._sample_noise(len(far_sig), rng, np_rng)
        snr_rt = rng.uniform(26.0, 44.0)
        return far_sig + ns * (10.0 ** (-snr_rt / 20.0))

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

    def _build_transition(
        self,
        rng: random.Random,
        np_rng: np.random.Generator,
        speed: float,
        main_dbfs: float,
    ) -> tp.Tuple[np.ndarray, np.ndarray, np.ndarray, float]:
        """Build 1 of 6 multi-segment temporal transition clips with exact 0.512 s onset_mask."""
        L = self.cfg.segment
        sr = self.cfg.sr
        onset_len = 8192  # 0.512 s
        onset_mask = np.zeros(L, dtype=np.float32)
        noisy = np.zeros(L, dtype=np.float32)
        clean = np.zeros(L, dtype=np.float32)

        t_type = rng.choices(["T1", "T2", "T3", "T4", "T5", "T6"], weights=[0.20, 0.28, 0.18, 0.14, 0.14, 0.06])[0]
        use_med = rng.random() < 0.25
        rir_pool = "med" if use_med else "far"
        trans_tgt_db = 28.0 if use_med else 50.0

        spk_me = self._pick_speaker(rng)
        spk_oth = self._pick_speaker(rng, exclude=spk_me)
        me_raw = self._sample_speaker_stream(spk_me, L, rng, speed=speed)
        if rng.random() < self.cfg.mic_eq_prob:
            me_raw = _apply_random_mic_eq(me_raw, sr, rng)
        me = self._scale_to_dbfs(me_raw, main_dbfs)

        rir = self._pick_rir(rir_pool, rng)
        far_raw = self._convolve_preroll(spk_oth, L, rir, rng, speed=speed)
        far_raw = self._maybe_add_room_tone(far_raw, rng, np_rng)
        far_dbfs = main_dbfs - rng.uniform(-1.0, 5.0)
        far = self._scale_to_dbfs(far_raw, far_dbfs)

        if t_type == "T1":
            # sil(1.0..3.5s) -> far/med(rest)
            t0 = int(rng.uniform(1.0, 3.5) * sr)
            noisy[t0:] = far[t0:]
            onset_mask[t0 : min(L, t0 + onset_len)] = 1.0
        elif t_type == "T2":
            # me(1.4..2.6s) -> sil(1.0..3.5s) -> far/med(rest)  [EXACT tsukuyomi room mode!]
            t_me = int(rng.uniform(1.4, 2.6) * sr)
            t_sil = int(rng.uniform(1.0, 3.5) * sr)
            t_far = min(L - int(1.5 * sr), t_me + t_sil)
            noisy[:t_me] = me[:t_me]
            clean[:t_me] = me[:t_me]
            noisy[t_far:] = far[t_far:]
            onset_mask[t_far : min(L, t_far + onset_len)] = 1.0
        elif t_type == "T3":
            # me(2.0..4.0s) -> 0s gap -> far/med(rest)
            t0 = int(rng.uniform(2.0, 4.0) * sr)
            noisy[:t0] = me[:t0]
            clean[:t0] = me[:t0]
            noisy[t0:] = far[t0:]
            onset_mask[t0 : min(L, t0 + onset_len)] = 1.0
        elif t_type == "T4":
            # far/med(1.8..4.0s) -> 0s gap -> me(rest)  [instant wake-up from suppression!]
            t0 = int(rng.uniform(1.8, 4.0) * sr)
            noisy[:t0] = far[:t0]
            noisy[t0:] = me[t0:]
            clean[t0:] = me[t0:]
            onset_mask[t0 : min(L, t0 + onset_len)] = 1.0
        elif t_type == "T5":
            # overlap(2.2..4.2s) -> far/med continues alone(rest)
            t0 = int(rng.uniform(2.2, 4.2) * sr)
            sir = self._sample_sir(rng)
            far_ov = self._scale_to_dbfs(far_raw, main_dbfs - sir)
            noisy[:t0] = me[:t0] + far_ov[:t0]
            clean[:t0] = me[:t0]
            noisy[t0:] = far_ov[t0:]
            onset_mask[t0 : min(L, t0 + onset_len)] = 1.0
        else:
            # T6: sil(1.0..3.0s) -> me(rest)
            t0 = int(rng.uniform(1.0, 3.0) * sr)
            noisy[t0:] = me[t0:]
            clean[t0:] = me[t0:]
            onset_mask[t0 : min(L, t0 + onset_len)] = 1.0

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
        trans_tgt_db = 50.0

        if role_code == ROLE_TRANSITION:
            noisy, clean, onset_mask, trans_tgt_db = self._build_transition(rng, np_rng, speed, main_dbfs)
            role = ROLE_TRANSITION
        elif role_code == ROLE_DRY:
            spk = self._pick_speaker(rng)
            x = self._sample_speaker_stream(spk, L, rng, speed=speed)
            if rng.random() < self.cfg.mic_eq_prob:
                x = _apply_random_mic_eq(x, sr, rng)
            clean = self._scale_to_dbfs(x, main_dbfs)
            noisy = clean.copy()
            role = ROLE_DRY
        elif role_code == ROLE_NEAR_RIR:
            spk = self._pick_speaker(rng)
            rir = self._pick_rir("near", rng)
            x = self._convolve_preroll(spk, L, rir, rng, speed=speed)
            if rng.random() < self.cfg.mic_eq_prob:
                x = _apply_random_mic_eq(x, sr, rng)
            clean = self._scale_to_dbfs(x, main_dbfs)
            noisy = clean.copy()
            role = ROLE_NEAR_RIR
        elif role_code == ROLE_NEAR_NOISE:
            spk = self._pick_speaker(rng)
            x = self._sample_speaker_stream(spk, L, rng, speed=speed)
            if rng.random() < self.cfg.mic_eq_prob:
                x = _apply_random_mic_eq(x, sr, rng)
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
            # ROLE_OVERLAP or (-1 = overlap + noise)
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
            if rng.random() < self.cfg.mic_eq_prob:
                me_raw = _apply_random_mic_eq(me_raw, sr, rng)
            clean = self._scale_to_dbfs(me_raw, main_dbfs)

            # Partial activity (silences part of clean so model practices pausing/waking during far speech)
            if rng.random() < self.cfg.partial_activity_prob:
                if rng.random() < 0.5:
                    # Far starts first, then me enters
                    t_cut = int(rng.uniform(0.5, 2.2) * sr)
                    clean[:t_cut] = 0.0
                else:
                    # Me stops early, far continues
                    t_cut = int(rng.uniform(L * 0.5 / sr, L * 0.85 / sr) * sr)
                    clean[t_cut:] = 0.0

            # Interference speaker (symmetrically paired speed when high_f0!)
            oth_speed = speed * rng.uniform(0.94, 1.06) if is_hif0 else (rng.uniform(*self.cfg.pitch_speed_range) if rng.random() < self.cfg.pitch_speed_prob else 1.0)
            pool = "med" if rng.random() < self.cfg.med_rir_prob_overlap else "far"
            interf = self._convolve_preroll(spk_oth, L, self._pick_rir(pool, rng), rng, speed=oth_speed)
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

        # Soft peak protection (identical scaling on noisy & clean to preserve exact gain!)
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
