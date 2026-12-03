"""v4.1 分角色有界近场损失：保真合页 + 高梯度分辨率双讲分离 + 相对压制合页。

针对 v4 第 3 轮诊断（me alone 达 55.1 dB 但 dry 梯度比 overlap 大 53 倍导致 overlap/rt0.2 爬升过慢）：
1. dry_identity（role == 0）改为 39.0 dB SNR 合页：
   - 超过 39 dB（高于及格线 34.5 dB 达 +4.5 dB 余量）时梯度归零，绝不空耗模型容量去追 55-60 dB；
   - 一旦任意整句或 0.512s 活跃块跌破 39 dB，立刻给出清晰平滑梯度拉回。
2. overlap（role == 2）与 other_present（role == 1, 3）解除 log10(1+S*e) 的 1/500 梯度压缩：
   - 1.50x 尺度不变归一化压缩 STFT 损失（70% 幅度 + 30% 复数，提供逐时频格清晰掩蔽梯度）；
   - 1.00x 归一化波形 RMS 误差 ||eh-rc|| / (||rc||+eps)（全信噪比区间恒定梯度范数，强力阻止双讲误衰减）；
   - 0.15x 有上限负 SI-SDR（0.1 * relu(25 - sisdr_db)，直击 +9.3 dB 重叠及格线）；
   - 0.30x 停顿段相对压制合页（T=36 dB）。
3. absent（med_only == 4, far_only == 5, noise_only == 6）保持有界相对压制合页（T=23 dB / 46 dB），
   提升分组权重至 0.20 确保 rt0.2 drr+3 稳定跨过 -19 dB 且达标后停止推动。
"""
from __future__ import annotations

import torch
import torch.nn.functional as F
from torch import Tensor

from functional import CompressedSTFT

ROLE_DRY = 0
ROLE_NEAR_RIR = 1
ROLE_OVERLAP = 2
ROLE_NEAR_NOISE = 3
ROLE_MED_ONLY = 4
ROLE_FAR_ONLY = 5
ROLE_NOISE_ONLY = 6


def _snr_db(est: Tensor, ref: Tensor, eps: float = 1e-8) -> Tensor:
    err_p = (est - ref).pow(2).sum(dim=-1)
    ref_p = ref.pow(2).sum(dim=-1)
    return 10.0 * torch.log10((ref_p + eps) / (err_p + eps))


def _rel_rms(est: Tensor, ref: Tensor, eps: float = 1e-8) -> Tensor:
    err_r = (est - ref).pow(2).sum(dim=-1).add(eps).sqrt()
    ref_r = ref.pow(2).sum(dim=-1).add(eps).sqrt()
    return err_r / ref_r


def _sisdr_hinge(est: Tensor, ref: Tensor, cap_db: float = 25.0, eps: float = 1e-8) -> Tensor:
    dot = (est * ref).sum(dim=-1, keepdim=True)
    ref_p = ref.pow(2).sum(dim=-1, keepdim=True) + eps
    proj = (dot / ref_p) * ref
    e_noise = est - proj
    num = proj.pow(2).sum(dim=-1) + eps
    den = e_noise.pow(2).sum(dim=-1) + eps
    sisdr = 10.0 * torch.log10(num / den)
    # 防止反向信号（dot <= 0）获得虚假高 SI-SDR
    sisdr = torch.where(dot.squeeze(-1) > 0, sisdr, -sisdr.abs() - 10.0)
    return 0.1 * F.relu(cap_db - sisdr)


class NearFieldV4Loss:
    """v4.1 自包含分角色有界损失管理器。"""

    def __init__(
        self,
        n_fft: int = 512,
        hop_size: int = 256,
        win_size: int = 512,
        compression: float = 0.3,
        w_dry: float = 0.22,
        w_overlap: float = 0.54,
        w_other_present: float = 0.08,
        w_absent: float = 0.16,
        dry_target_db: float = 38.5,
        med_target_db: float = 22.0,
        far_target_db: float = 46.0,
        w_sisdr: float = 0.35,
        w_under: float = 0.22,
        w_pause: float = 0.25,
        chunk_snr_samples: int = 8192,    # 0.512 s
        chunk_sisdr_samples: int = 16384, # 1.024 s
    ):
        self.stft = CompressedSTFT(
            n_fft=n_fft,
            hop_size=hop_size,
            win_size=win_size,
            compression=compression,
            win_type="hann",
            discard_last_freq_bin=True,
        )
        self.w_dry = float(w_dry)
        self.w_overlap = float(w_overlap)
        self.w_other_present = float(w_other_present)
        self.w_absent = float(w_absent)
        self.dry_target_db = float(dry_target_db)
        self.med_target_db = float(med_target_db)
        self.far_target_db = float(far_target_db)
        self.w_sisdr = float(w_sisdr)
        self.w_under = float(w_under)
        self.w_pause = float(w_pause)
        self.chunk_snr = int(chunk_snr_samples)
        self.chunk_sisdr = int(chunk_sisdr_samples)
        self._names = ("dry", "overlap", "other", "absent", "total")
        self._sums = {}
        self._cnts = {}
        self._last = {}

    def initialize(self, device, dtype):
        self.stft.to(device=device, dtype=torch.float32)
        self._sums = {k: torch.zeros(1, device=device, dtype=torch.float32) for k in self._names}
        self._cnts = {k: 0 for k in self._names}
        self._last = {k: 0.0 for k in self._names}

    def _norm_spec_loss(self, wav_hat: Tensor, wav_ref: Tensor) -> Tensor:
        """尺度不变的重建压缩 STFT 损失（70% 幅度 + 30% 复数），按样本能量归一化。"""
        s_hat = self.stft(wav_hat)
        s_ref = self.stft(wav_ref)
        mag_hat = torch.linalg.norm(s_hat, dim=-1).clamp(min=1e-6)
        mag_ref = torch.linalg.norm(s_ref, dim=-1).clamp(min=1e-6)
        ref_e = s_ref.pow(2).sum(dim=(1, 2, 3)).clamp(min=1e-6)
        cplx_err = (s_hat - s_ref).pow(2).sum(dim=(1, 2, 3)) / ref_e
        mag_err = (mag_hat - mag_ref).pow(2).sum(dim=(1, 2)) / (mag_ref.pow(2).sum(dim=(1, 2)).clamp(min=1e-6))
        return 0.70 * mag_err + 0.30 * cplx_err

    def _dry_hinge(self, est: Tensor, ref: Tensor) -> Tensor:
        """干声保真合页：整句与 0.512s 活跃分块达到 dry_target_db（39 dB）后梯度归零。"""
        full = 0.1 * F.relu(self.dry_target_db - _snr_db(est, ref))
        B, L = ref.shape
        n_c = L // self.chunk_snr
        if n_c == 0:
            return full
        ec = est[:, : n_c * self.chunk_snr].reshape(B, n_c, self.chunk_snr)
        rc = ref[:, : n_c * self.chunk_snr].reshape(B, n_c, self.chunk_snr)
        clip_rms = ref.pow(2).mean(dim=-1, keepdim=True).sqrt()
        chunk_rms = rc.pow(2).mean(dim=-1).sqrt()
        act = (chunk_rms > 0.15 * clip_rms) & (chunk_rms > 1e-4)
        per_c = 0.1 * F.relu(self.dry_target_db - _snr_db(ec, rc))
        act_f = act.float()
        has_act = act_f.sum(dim=-1) > 0
        c_mean = (per_c * act_f).sum(dim=-1) / act_f.sum(dim=-1).clamp(min=1.0)
        return torch.where(has_act, 0.5 * full + 0.5 * c_mean, full)

    def _chunked_rel_rms(self, est: Tensor, ref: Tensor) -> Tensor:
        full = _rel_rms(est, ref)
        B, L = ref.shape
        n_c = L // self.chunk_snr
        if n_c == 0:
            return full
        ec = est[:, : n_c * self.chunk_snr].reshape(B, n_c, self.chunk_snr)
        rc = ref[:, : n_c * self.chunk_snr].reshape(B, n_c, self.chunk_snr)
        clip_rms = ref.pow(2).mean(dim=-1, keepdim=True).sqrt()
        chunk_rms = rc.pow(2).mean(dim=-1).sqrt()
        act = (chunk_rms > 0.15 * clip_rms) & (chunk_rms > 1e-4)
        per_c = _rel_rms(ec, rc)
        act_f = act.float()
        has_act = act_f.sum(dim=-1) > 0
        c_mean = (per_c * act_f).sum(dim=-1) / act_f.sum(dim=-1).clamp(min=1.0)
        return torch.where(has_act, 0.5 * full + 0.5 * c_mean, full)

    def _chunked_sisdr(self, est: Tensor, ref: Tensor, cap_db: float = 25.0) -> Tensor:
        full = _sisdr_hinge(est, ref, cap_db)
        B, L = ref.shape
        n_c = L // self.chunk_sisdr
        if n_c == 0:
            return full
        ec = est[:, : n_c * self.chunk_sisdr].reshape(B, n_c, self.chunk_sisdr)
        rc = ref[:, : n_c * self.chunk_sisdr].reshape(B, n_c, self.chunk_sisdr)
        clip_rms = ref.pow(2).mean(dim=-1, keepdim=True).sqrt()
        chunk_rms = rc.pow(2).mean(dim=-1).sqrt()
        act = (chunk_rms > 0.15 * clip_rms) & (chunk_rms > 1e-4)
        per_c = _sisdr_hinge(ec, rc, cap_db)
        act_f = act.float()
        has_act = act_f.sum(dim=-1) > 0
        c_mean = (per_c * act_f).sum(dim=-1) / act_f.sum(dim=-1).clamp(min=1.0)
        return torch.where(has_act, 0.5 * full + 0.5 * c_mean, full)

    def _under_est_penalty(self, est: Tensor, ref: Tensor, tol_db: float = 1.5, eps: float = 1e-8) -> Tensor:
        """非对称误衰减惩罚：若双讲活跃 0.512s 分块输出比目标轻超 1.5 dB，强力惩罚以杜绝低 SIR 误静音。"""
        B, L = ref.shape
        n_c = L // self.chunk_snr
        if n_c == 0:
            return torch.zeros(B, device=est.device, dtype=est.dtype)
        ec = est[:, : n_c * self.chunk_snr].reshape(B, n_c, self.chunk_snr)
        rc = ref[:, : n_c * self.chunk_snr].reshape(B, n_c, self.chunk_snr)
        clip_rms = ref.pow(2).mean(dim=-1, keepdim=True).sqrt()
        rc_p = rc.pow(2).mean(dim=-1)
        ec_p = ec.pow(2).mean(dim=-1)
        act = (rc_p.sqrt() > 0.15 * clip_rms) & (rc_p.sqrt() > 1e-4)
        under_db = F.relu(10.0 * torch.log10((rc_p + eps) / (ec_p + eps)) - tol_db)
        af = act.float()
        return (under_db * af).sum(dim=-1) / af.sum(dim=-1).clamp(min=1.0)

    def _pause_hinge(self, est: Tensor, ref: Tensor, noisy: Tensor, target_db: float = 36.0) -> Tensor:
        B, L = ref.shape
        n_c = L // self.chunk_snr
        if n_c == 0:
            return torch.zeros(B, device=est.device, dtype=est.dtype)
        ec = est[:, : n_c * self.chunk_snr].reshape(B, n_c, self.chunk_snr)
        rc = ref[:, : n_c * self.chunk_snr].reshape(B, n_c, self.chunk_snr)
        xc = noisy[:, : n_c * self.chunk_snr].reshape(B, n_c, self.chunk_snr)
        clip_x_rms = noisy.pow(2).mean(dim=-1, keepdim=True).sqrt()
        ref_rms = rc.pow(2).mean(dim=-1).sqrt()
        x_rms = xc.pow(2).mean(dim=-1).sqrt()
        is_pause = (ref_rms < 1e-4) & (x_rms > 0.15 * clip_x_rms) & (x_rms > 1e-3)
        p_hat = ec.pow(2).mean(dim=-1) + 1e-10
        p_in = xc.pow(2).mean(dim=-1) + 1e-10
        rel_db = 10.0 * torch.log10(p_hat / p_in)
        hinge = 0.1 * F.relu(rel_db + target_db)
        pf = is_pause.float()
        return (hinge * pf).sum(dim=-1) / pf.sum(dim=-1).clamp(min=1.0)

    def calculate(
        self,
        wav_hat: Tensor,
        spec_hat: Tensor,
        wav_clean: Tensor,
        spec_clean: Tensor,
        wav_noisy: Tensor,
        role: Tensor,
    ) -> Tensor:
        with torch.amp.autocast("cuda", enabled=False):
            return self._calculate_fp32(wav_hat, wav_clean, wav_noisy, role)

    def _calculate_fp32(
        self,
        wav_hat: Tensor,
        wav_clean: Tensor,
        wav_noisy: Tensor,
        role: Tensor,
    ) -> Tensor:
        eh = wav_hat.float()
        rc = wav_clean.float()
        xn = wav_noisy.float()

        zero = eh.sum() * 0.0
        total = zero
        w_sum = 0.0

        # 1. Exact dry identity (role == 0): 39 dB 合页，达标后梯度为 0！
        m_dry = (role == ROLE_DRY)
        if m_dry.any():
            dh = self._dry_hinge(eh[m_dry], rc[m_dry])
            # 仅对尚未达到 39 dB 的样本施加轻量谱保真，避免无休止压榨 55+ dB
            need_mask = (dh > 0).float()
            l_dry = (dh + 0.30 * need_mask * self._norm_spec_loss(eh[m_dry], rc[m_dry])).mean()
            total = total + self.w_dry * l_dry
            w_sum += self.w_dry
            self._sums["dry"].add_(l_dry.detach(), alpha=int(m_dry.sum()))
            self._cnts["dry"] += int(m_dry.sum())
            self._last["dry"] = float(l_dry.detach())

        # 2. Overlap (role == 2): 高分辨率时频谱掩蔽 + 恒定梯度波形保真 + SI-SDR + 非对称防误衰减
        m_ov = (role == ROLE_OVERLAP)
        if m_ov.any():
            l_ov = (
                1.50 * self._norm_spec_loss(eh[m_ov], rc[m_ov])
                + 1.00 * self._chunked_rel_rms(eh[m_ov], rc[m_ov])
                + self.w_sisdr * self._chunked_sisdr(eh[m_ov], rc[m_ov], cap_db=25.0)
                + self.w_under * self._under_est_penalty(eh[m_ov], rc[m_ov], tol_db=1.5)
                + self.w_pause * self._pause_hinge(eh[m_ov], rc[m_ov], xn[m_ov], target_db=36.0)
            ).mean()
            total = total + self.w_overlap * l_ov
            w_sum += self.w_overlap
            self._sums["overlap"].add_(l_ov.detach(), alpha=int(m_ov.sum()))
            self._cnts["overlap"] += int(m_ov.sum())
            self._last["overlap"] = float(l_ov.detach())

        # 3. Other target-present (near_rir == 1, near_noise == 3)
        m_oth = (role == ROLE_NEAR_RIR) | (role == ROLE_NEAR_NOISE)
        if m_oth.any():
            l_oth = (
                1.20 * self._norm_spec_loss(eh[m_oth], rc[m_oth])
                + 0.80 * self._chunked_rel_rms(eh[m_oth], rc[m_oth])
            ).mean()
            total = total + self.w_other_present * l_oth
            w_sum += self.w_other_present
            self._sums["other"].add_(l_oth.detach(), alpha=int(m_oth.sum()))
            self._cnts["other"] += int(m_oth.sum())
            self._last["other"] = float(l_oth.detach())

        # 4. Target-absent (med_only == 4, far_only == 5, noise_only == 6) -> 相对压制合页损失
        m_abs = (role == ROLE_MED_ONLY) | (role == ROLE_FAR_ONLY) | (role == ROLE_NOISE_ONLY)
        if m_abs.any():
            p_hat = eh[m_abs].pow(2).mean(dim=-1) + 1e-10
            p_in = xn[m_abs].pow(2).mean(dim=-1) + 1e-10
            rel_db = 10.0 * torch.log10(p_hat / p_in)
            tgt = torch.where(
                role[m_abs] == ROLE_MED_ONLY,
                torch.full_like(rel_db, self.med_target_db),
                torch.full_like(rel_db, self.far_target_db),
            )
            l_abs_full = 0.1 * F.relu(rel_db + tgt)
            B_a, L_a = eh[m_abs].shape
            n_c = L_a // self.chunk_snr
            if n_c > 0:
                ec = eh[m_abs][:, : n_c * self.chunk_snr].reshape(B_a, n_c, self.chunk_snr)
                xc = xn[m_abs][:, : n_c * self.chunk_snr].reshape(B_a, n_c, self.chunk_snr)
                p_hc = ec.pow(2).mean(dim=-1) + 1e-10
                p_xc = xc.pow(2).mean(dim=-1) + 1e-10
                rel_c = 10.0 * torch.log10(p_hc / p_xc)
                act_x = p_xc > (0.05 * p_in.unsqueeze(-1))
                h_c = 0.1 * F.relu(rel_c + tgt.unsqueeze(-1))
                l_abs_c = (h_c * act_x.float()).sum(dim=-1) / act_x.float().sum(dim=-1).clamp(min=1.0)
                l_abs = (0.5 * l_abs_full + 0.5 * l_abs_c).mean()
            else:
                l_abs = l_abs_full.mean()
            total = total + self.w_absent * l_abs
            w_sum += self.w_absent
            self._sums["absent"].add_(l_abs.detach(), alpha=int(m_abs.sum()))
            self._cnts["absent"] += int(m_abs.sum())
            self._last["absent"] = float(l_abs.detach())

        if w_sum > 0.0:
            total = total / w_sum

        B = eh.size(0)
        self._sums["total"].add_(total.detach(), alpha=B)
        self._cnts["total"] += B
        self._last["total"] = float(total.detach())
        return total

    def print(self) -> str:
        parts = []
        for k in self._names:
            if self._cnts.get(k, 0) > 0:
                parts.append(f"{k}: {self._last[k]:.3f}")
        return "  " + "  ".join(parts)

    def reduce(self) -> dict:
        out = {}
        for k in self._names:
            c = max(1, self._cnts.get(k, 0))
            out[f"loss/{k}"] = float((self._sums[k] / c).item())
        return out
