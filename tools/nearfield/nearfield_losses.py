"""v3 近场损失扩展：为 FastEnhancer 注册分块（0.5 秒）NearFieldSNR 损失。

按 0.5 秒子块独立计算：
- 有近场目标语音的子块：尺度相关 SNR（上限 +45 dB），同时消除起音慢热并锚定干声 0 dB 直通与 >= 34.5 dB SI-SDR；
- 无近场目标语音的子块（仅远/中场、仅噪声或本人停顿段）：对数能量压制至 -55 dBFS，防止 GRU 锁存（latching）。
"""
from __future__ import annotations

import torch
from torch import Tensor

from losses import _Loss, InputType, LOSS_CLASS


class NearFieldSNR(_Loss):
    def __init__(
        self,
        weight: float,
        chunk_samples: int = 8192,
        active_floor_db: float = -45.0,
        silent_floor_db: float = -55.0,
        silent_weight: float = 0.35,
        active_thresh: float = 1e-6,
    ):
        super().__init__(weight, InputType.WAV)
        self.chunk_samples = chunk_samples
        self.active_eps = 10.0 ** (active_floor_db / 10.0)
        self.active_floor_db = active_floor_db
        self.silent_eps = 10.0 ** (silent_floor_db / 10.0)
        self.silent_floor_db = silent_floor_db
        self.silent_weight = silent_weight
        self.active_thresh = active_thresh

    def _calculate(self, wav_hat: Tensor, wav: Tensor) -> Tensor:
        with torch.amp.autocast("cuda", enabled=False):
            est = wav_hat.float()
            ref = wav.float()
            B, T = ref.shape
            c = self.chunk_samples
            n_chunks = max(1, T // c)
            est_c = est[:, : n_chunks * c].reshape(B * n_chunks, c)
            ref_c = ref[:, : n_chunks * c].reshape(B * n_chunks, c)

            ref_pow = torch.mean(ref_c * ref_c, dim=-1)
            err_pow = torch.mean((est_c - ref_c) ** 2, dim=-1)
            is_active = ref_pow > self.active_thresh

            snr_loss = 10.0 * torch.log10(err_pow / (ref_pow + 1e-9) + self.active_eps) - self.active_floor_db
            est_pow = torch.mean(est_c * est_c, dim=-1)
            sil_loss = (10.0 * torch.log10(est_pow + self.silent_eps) - self.silent_floor_db) * self.silent_weight

            per_chunk = torch.where(is_active, snr_loss, sil_loss)
            return per_chunk.mean()


LOSS_CLASS["nearfield_snr"] = NearFieldSNR
