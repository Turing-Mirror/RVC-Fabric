"""近场人声训练数据：在 FastEnhancer 训练框架里按需合成「近处本人 + 远处他人 + 噪声」。

目标（clean）只含离麦克风很近的说话人（直达声加极早反射）；输入（noisy）另外叠加：
远处带混响的他人说话、较轻的近处他人说话、噪声。部分样本没有本人说话，此时目标为静音，
用来学会「本人没开口时什么也不放」。

房间脉冲响应预先生成成一个库（`build_rir_bank`），训练时随机取用，避免逐条模拟拖慢读数据。
所有参数在 `NearFieldConfig` 里，训练配置文件的 `data.nearfield` 一节可逐项覆盖。
"""
from __future__ import annotations

import dataclasses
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
class NearFieldConfig:
    sr: int = 16000
    segment: int = 48000                    # 每条样本长度（样本数）
    target_prob: float = 0.85               # 含本人说话的比例
    target_gap: tp.Tuple[float, float] = (0.0, 0.8)   # 本人句间停顿（秒）
    near_rir_prob: float = 0.6              # 本人声音带近场房间响应的比例
    early_ms: float = 2.5                   # 目标保留的早期反射长度
    far_count: tp.Tuple[int, int] = (1, 2)  # 远处说话人数
    far_prob: float = 0.85                  # 含远处说话人的比例
    far_sir_db: tp.Tuple[float, float] = (-10.0, 15.0)   # 本人相对远处他人的能量差
    near_other_prob: float = 0.15           # 含较轻近处他人的比例
    near_other_sir_db: tp.Tuple[float, float] = (8.0, 20.0)
    noise_prob: float = 0.8
    snr_db: tp.Tuple[float, float] = (-5.0, 25.0)
    noise_reverb_prob: float = 0.5
    level_dbfs: tp.Tuple[float, float] = (-38.0, -12.0)  # 输入整体电平
    activity_db: float = -40.0


def list_audio(dirs: tp.Sequence[str]) -> tp.List[str]:
    files: tp.List[str] = []
    for d in dirs:
        for p in Path(d).rglob("*"):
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
# 房间脉冲响应库
# ---------------------------------------------------------------------------

def _tail(rng: np.random.Generator, sr: int, rt60: float, start: int, length: int) -> np.ndarray:
    """指数衰减的噪声尾巴，高频衰减更快（两段）。"""
    t = np.arange(length) / sr
    noise = rng.standard_normal(length)
    low = np.convolve(noise, np.ones(8) / 8, mode="same")
    high = noise - low
    decay_low = np.exp(-6.9 * t / rt60)
    decay_high = np.exp(-6.9 * t / (rt60 * 0.6))
    tail = low * decay_low + high * decay_high
    tail[:start] = 0
    return tail


def make_rir(rng: np.random.Generator, sr: int, room: np.ndarray, rt60: float,
             src: np.ndarray, mic: np.ndarray, max_len: int) -> np.ndarray:
    """直达声 + 二阶镜像反射 + 混响尾巴。直达声对齐到第 0 个样本，幅度归一为 1。"""
    import itertools

    d0 = float(np.linalg.norm(src - mic))
    delay0 = d0 / SPEED_OF_SOUND
    beta = np.sqrt(max(1e-3, 1 - (0.161 * room.prod()) / (rt60 * 2 * (room[0] * room[1] + room[1] * room[2] + room[0] * room[2]))))
    h = np.zeros(max_len)
    for nx, ny, nz in itertools.product(range(-2, 3), repeat=3):
        if abs(nx) + abs(ny) + abs(nz) > 2:
            continue
        img = np.array([
            nx * room[0] + (src[0] if nx % 2 == 0 else room[0] - src[0]),
            ny * room[1] + (src[1] if ny % 2 == 0 else room[1] - src[1]),
            nz * room[2] + (src[2] if nz % 2 == 0 else room[2] - src[2]),
        ])
        d = float(np.linalg.norm(img - mic))
        k = int(round((d / SPEED_OF_SOUND - delay0) * sr))
        if 0 <= k < max_len:
            h[k] += (beta ** (abs(nx) + abs(ny) + abs(nz))) * d0 / max(d, 1e-3)
    first_reflection = int(np.argmax(h[1:] > 0)) + 1 if (h[1:] > 0).any() else 1
    # 尾巴能量按房间临界距离设定：离得越远，混响相对直达声越强。
    volume = room.prod()
    critical = 0.057 * np.sqrt(volume / rt60)
    tail = _tail(rng, sr, rt60, first_reflection, max_len)
    tail *= (d0 / critical) / (np.sqrt(np.sum(tail ** 2)) + 1e-9)
    return (h + tail).astype(np.float32)


def build_rir_bank(out: str, rooms: int, sr: int = 16000, far_per_room: int = 3,
                   max_seconds: float = 1.0, seed: int = 0) -> None:
    """生成 `rooms` 个随机房间，每个房间 1 条近场、`far_per_room` 条远场响应，存成 npz。"""
    rng = np.random.default_rng(seed)
    max_len = int(sr * max_seconds)
    near, far = [], []
    for _ in range(rooms):
        room = np.array([rng.uniform(2.5, 9), rng.uniform(2.5, 8), rng.uniform(2.3, 3.8)])
        rt60 = float(rng.uniform(0.15, 1.0))
        mic = np.array([rng.uniform(0.5, room[0] - 0.5), rng.uniform(0.5, room[1] - 0.5), rng.uniform(0.7, 1.6)])

        def place(dmin: float, dmax: float) -> np.ndarray:
            for _ in range(100):
                d = rng.uniform(dmin, dmax)
                v = rng.standard_normal(3)
                v[2] *= 0.3
                p = mic + d * v / np.linalg.norm(v)
                if np.all(p > 0.2) and np.all(p < room - 0.2):
                    return p
            return np.clip(mic + np.array([dmin, 0, 0]), 0.2, room - 0.2)

        near.append(make_rir(rng, sr, room, rt60, place(0.03, 0.4), mic, max_len))
        for _ in range(far_per_room):
            far.append(make_rir(rng, sr, room, rt60, place(1.0, 6.0), mic, max_len))
    np.savez_compressed(out, near=np.stack(near), far=np.stack(far), sr=sr)


# ---------------------------------------------------------------------------
# 数据集
# ---------------------------------------------------------------------------

class NearFieldDataset(data.Dataset):
    """FastEnhancer 的数据集接口：返回 clean、noisy（以及验证时的 wav_len）。"""

    def __init__(self, hp, keys: tp.List[str], textprocessor=None, mode: str = "train",
                 batch_size: int = 1, verbose: bool = False):
        super().__init__()
        self.keys = keys
        nf = dict(getattr(hp, "nearfield", {}) or {})
        self.cfg = NearFieldConfig(**{k: (tuple(v) if isinstance(v, list) else v) for k, v in nf.items()})
        self.cfg.sr = hp.sampling_rate
        h = hp[mode]
        self.length = int(h["length"])
        self.fixed_seed = h.get("seed", None) if hasattr(h, "get") else getattr(h, "seed", None)
        self.speech = list_audio(h["speech_dirs"])
        self.noise = list_audio(h["noise_dirs"])
        bank = np.load(h["rir_bank"])
        self.near_rir, self.far_rir = bank["near"], bank["far"]
        self.early = int(self.cfg.early_ms / 1000 * self.cfg.sr)
        if verbose:
            print(f"[nearfield:{mode}] speech {len(self.speech)} noise {len(self.noise)} "
                  f"rir near {len(self.near_rir)} far {len(self.far_rir)}")

    def __len__(self) -> int:
        return self.length

    def shuffle(self, seed: int) -> None:
        # Training samples are synthesized on the fly with fresh OS entropy per item.
        self._epoch_seed = seed

    def _load(self, rng: random.Random, files: tp.List[str], n: int, gap: tp.Tuple[float, float] = (0, 0)) -> np.ndarray:
        out = np.zeros(n, np.float32)
        pos = int(rng.uniform(0, gap[1]) * self.cfg.sr) if gap[1] > 0 else 0
        for _ in range(20):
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
                x = x[start:start + n - pos]
            a = active_rms(x, self.cfg.sr, self.cfg.activity_db)
            if a < 1e-5:
                continue
            out[pos:pos + len(x)] = x / a * 0.05
            pos += len(x) + int(rng.uniform(*gap) * self.cfg.sr)
        return out

    def _conv(self, x: np.ndarray, h: np.ndarray) -> np.ndarray:
        return oaconvolve(x, h)[: len(x)].astype(np.float32)

    def __getitem__(self, idx: int) -> tp.Dict[str, tp.Any]:
        c = self.cfg
        seed = (self.fixed_seed * 1_000_003 + idx) if self.fixed_seed is not None else None
        rng = random.Random(seed)
        n = c.segment
        target = np.zeros(n, np.float32)
        mix = np.zeros(n, np.float32)
        ref_level = 0.05
        if rng.random() < c.target_prob:
            dry = self._load(rng, self.speech, n, c.target_gap)
            if rng.random() < c.near_rir_prob:
                h = self.near_rir[rng.randrange(len(self.near_rir))]
                target = self._conv(dry, h[: self.early + 1])
                mix += self._conv(dry, h)
            else:
                target = dry
                mix += dry
            ref_level = max(active_rms(target, c.sr, c.activity_db), 1e-4)
        if rng.random() < c.far_prob:
            for _ in range(rng.randint(*c.far_count)):
                o = self._conv(self._load(rng, self.speech, n, (0.0, 1.0)), self.far_rir[rng.randrange(len(self.far_rir))])
                o *= ref_level / max(active_rms(o, c.sr, c.activity_db), 1e-5) * 10 ** (-rng.uniform(*c.far_sir_db) / 20)
                mix += o
        if rng.random() < c.near_other_prob:
            o = self._load(rng, self.speech, n, (0.0, 1.0))
            o *= ref_level / max(active_rms(o, c.sr, c.activity_db), 1e-5) * 10 ** (-rng.uniform(*c.near_other_sir_db) / 20)
            mix += o
        if self.noise and rng.random() < c.noise_prob:
            z = self._load(rng, self.noise, n)
            if rng.random() < c.noise_reverb_prob:
                z = self._conv(z, self.far_rir[rng.randrange(len(self.far_rir))])
            z *= ref_level / max(rms(z), 1e-5) * 10 ** (-rng.uniform(*c.snr_db) / 20)
            mix += z
        gain = 10 ** (rng.uniform(*c.level_dbfs) / 20) / max(rms(mix), 1e-5)
        peak = max(np.abs(mix).max() * gain, np.abs(target).max() * gain, 1e-9)
        if peak > 0.99:
            gain *= 0.99 / peak
        out: tp.Dict[str, tp.Any] = {}
        if "clean" in self.keys:
            out["clean"] = torch.from_numpy(target * gain)
        if "noisy" in self.keys:
            out["noisy"] = torch.from_numpy(mix * gain)
        if "wav_len" in self.keys:
            out["wav_len"] = n
        return out
