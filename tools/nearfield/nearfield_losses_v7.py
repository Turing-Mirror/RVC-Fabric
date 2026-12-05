"""v7 Role-Aware Multi-Resolution + Equal-Band + Target-Projection Loss (+ Optional DISPATCH KD).

Fixes every loss weakness identified in v6 diagnostics:
1. Equal-Band Complex STFT Loss (`EqualBandComplexLoss`) over {0-1 kHz, 1-3 kHz, 3-8 kHz}:
   - Forces 3-8 kHz harmonic & sibilant separation to receive equal gradient share (1/3 each).
2. Target-Projection Gain Penalty (`_proj_gain_penalty`):
   - Computes true target projection `a = <est, ref> / (||ref||^2 + eps)` on active chunks and
     penalizes `a not in [0.90, 1.10]` (unlike output-RMS checks, cannot be cheated by interference leakage!).
3. Raised Bounded Suppression Margins:
   - `med_target_db = 48.0..52.0` (up from 28 dB), `far_target_db = 58.0` (up from 52 dB),
     `dry_target_db = 44.0` (singularity-free linear rel_rms hinge).
4. Dual-Window Transition Onset Weighting:
   - Enforces strong suppression / wake-up on BOTH the first 128 ms (ultra-fast onset) AND
     first 512 ms after every transition boundary.
5. Optional DISPATCH Selective Patch Distillation (`dispatch_kd_loss`):
   - Strictly commercial teacher -> student patch-wise L1 STFT distillation active ONLY where
     the teacher beats the student against ground-truth target, and NEVER on target-absent clips.
"""
from __future__ import annotations

import typing as tp

import torch
import torch.nn as nn
import torch.nn.functional as F
from torch import Tensor

from nearfield_losses_v6 import (
    ROLE_DRY,
    ROLE_FAR_ONLY,
    ROLE_MED_ONLY,
    ROLE_NEAR_NOISE,
    ROLE_NEAR_RIR,
    ROLE_NOISE_ONLY,
    ROLE_OVERLAP,
    ROLE_TRANSITION,
    MultiResCompressedSTFTLoss,
    _rel_rms,
    _sisdr_hinge,
)


class EqualBandComplexLoss(nn.Module):
    """Equal-weighted compressed complex STFT error across {0-1 kHz, 1-3 kHz, 3-8 kHz}."""

    def __init__(self, n_fft: int = 512, sr: int = 16000, compression: float = 0.3):
        super().__init__()
        self.n_fft = int(n_fft)
        self.hop = self.n_fft // 4
        self.compression = float(compression)
        self.register_buffer("win", torch.hann_window(self.n_fft, periodic=True))
        # Bin boundaries for 16 kHz, n_fft=512 (31.25 Hz/bin -> 257 bins)
        b1 = int(round(1000.0 * self.n_fft / sr))  # 32
        b2 = int(round(3000.0 * self.n_fft / sr))  # 96
        self.bands = ((1, b1), (b1, b2), (b2, self.n_fft // 2 + 1))

    def forward(self, wav_hat: Tensor, wav_ref: Tensor) -> Tensor:
        sh = torch.stft(wav_hat, n_fft=self.n_fft, hop_length=self.hop, win_length=self.n_fft, window=self.win, return_complex=True)
        sr = torch.stft(wav_ref, n_fft=self.n_fft, hop_length=self.hop, win_length=self.n_fft, window=self.win, return_complex=True)
        mh = sh.abs().clamp(min=1e-7)
        mr = sr.abs().clamp(min=1e-7)
        ch = sh * mh.pow(self.compression - 1.0)
        cr = sr * mr.pow(self.compression - 1.0)
        mhc = mh.pow(self.compression)
        mrc = mr.pow(self.compression)

        tot = torch.zeros(wav_hat.size(0), device=wav_hat.device, dtype=torch.float32)
        for lo, hi in self.bands:
            diff_c = ch[:, lo:hi, :] - cr[:, lo:hi, :]
            ref_c = (cr[:, lo:hi, :].real.pow(2) + cr[:, lo:hi, :].imag.pow(2)).sum(dim=(1, 2)).clamp(min=1e-5)
            cplx_e = (diff_c.real.pow(2) + diff_c.imag.pow(2)).sum(dim=(1, 2)) / ref_c

            ref_m = mrc[:, lo:hi, :].pow(2).sum(dim=(1, 2)).clamp(min=1e-5)
            mag_e = (mhc[:, lo:hi, :] - mrc[:, lo:hi, :]).pow(2).sum(dim=(1, 2)) / ref_m
            tot = tot + (0.55 * mag_e + 0.45 * cplx_e)
        return tot / float(len(self.bands))


class DispatchPatchKDLoss(nn.Module):
    """Selective Patch Distillation (DISPATCH, ICASSP 2026) from an owned commercial teacher."""

    def __init__(self, n_fft: int = 512, patch_f: int = 16, patch_t: int = 8, compression: float = 0.3):
        super().__init__()
        self.n_fft = int(n_fft)
        self.hop = self.n_fft // 4
        self.patch_f = int(patch_f)
        self.patch_t = int(patch_t)
        self.compression = float(compression)
        self.register_buffer("win", torch.hann_window(self.n_fft, periodic=True))

    def _comp_spec(self, wav: Tensor) -> Tensor:
        s = torch.stft(wav, n_fft=self.n_fft, hop_length=self.hop, win_length=self.n_fft, window=self.win, return_complex=True)
        m = s.abs().clamp(min=1e-7)
        c = s * m.pow(self.compression - 1.0)
        return torch.stack([c.real, c.imag], dim=1)  # [B, 2, F, T]

    def forward(self, wav_s: Tensor, wav_t: Tensor, wav_ref: Tensor) -> Tensor:
        cs = self._comp_spec(wav_s)
        with torch.no_grad():
            ct = self._comp_spec(wav_t)
            cr = self._comp_spec(wav_ref)
            err_t = (ct - cr).abs().mean(dim=1, keepdim=True)  # [B, 1, F, T]
            err_s = (cs.detach() - cr).abs().mean(dim=1, keepdim=True)
            pt = F.avg_pool2d(err_t, kernel_size=(self.patch_f, self.patch_t), stride=(self.patch_f, self.patch_t))
            ps = F.avg_pool2d(err_s, kernel_size=(self.patch_f, self.patch_t), stride=(self.patch_f, self.patch_t))
            gate = (pt < ps).float()
            gate_full = F.interpolate(gate, size=cs.shape[-2:], mode="nearest")
        diff = (cs - ct).abs().mean(dim=1, keepdim=True)
        return (diff * gate_full).sum(dim=(1, 2, 3)) / gate_full.sum(dim=(1, 2, 3)).clamp(min=1.0)


class NearFieldV7Loss(nn.Module):
    """FP32 role-aware loss with Equal-Band 3-8 kHz emphasis and Target-Projection Gain guard."""

    def __init__(
        self,
        w_dry: float = 0.16,
        w_overlap: float = 0.44,
        w_other_present: float = 0.16,
        w_absent: float = 0.14,
        w_transition: float = 0.10,
        dry_target_db: float = 44.0,
        med_target_db: float = 48.0,
        far_target_db: float = 58.0,
        w_eqband: float = 0.35,
        w_sisdr: float = 0.55,
        w_sisdr_noise: float = 0.80,
        w_proj: float = 0.65,
        w_leak: float = 0.0,
        w_pause: float = 0.40,
        chunk_snr_samples: int = 8192,
        chunk_sisdr_samples: int = 16384,
    ):
        super().__init__()
        self.mr_stft = MultiResCompressedSTFTLoss(ffts=(256, 512, 1024), compression=0.3, mag_weight=0.65)
        self.eq_band = EqualBandComplexLoss(n_fft=512, sr=16000, compression=0.3)
        self.w_dry = float(w_dry)
        self.w_overlap = float(w_overlap)
        self.w_other_present = float(w_other_present)
        self.w_absent = float(w_absent)
        self.w_transition = float(w_transition)
        self.dry_target_db = float(dry_target_db)
        self.med_target_db = float(med_target_db)
        self.far_target_db = float(far_target_db)
        self.w_eqband = float(w_eqband)
        self.w_sisdr = float(w_sisdr)
        self.w_sisdr_noise = float(w_sisdr_noise)
        self.w_proj = float(w_proj)
        self.w_leak = float(w_leak)
        self.w_pause = float(w_pause)
        self.chunk_snr = int(chunk_snr_samples)
        self.chunk_sisdr = int(chunk_sisdr_samples)

    def _dry_hinge(self, est: Tensor, ref: Tensor) -> Tensor:
        thresh = 10.0 ** (-self.dry_target_db / 20.0)
        full = 4.5 * F.relu(_rel_rms(est, ref) - thresh)
        B, L = ref.shape
        n_c = L // self.chunk_snr
        if n_c == 0:
            return full
        ec = est[:, : n_c * self.chunk_snr].reshape(B, n_c, self.chunk_snr)
        rc = ref[:, : n_c * self.chunk_snr].reshape(B, n_c, self.chunk_snr)
        clip_rms = ref.pow(2).mean(dim=-1, keepdim=True).sqrt()
        chunk_rms = rc.pow(2).mean(dim=-1).sqrt()
        act = (chunk_rms > 0.12 * clip_rms) & (chunk_rms > 1e-4)
        per_c = 4.5 * F.relu(_rel_rms(ec, rc) - thresh)
        cw = torch.ones_like(per_c)
        cw[:, 0] = 3.0  # protect t=0..0.512s cold-start fidelity
        af = act.float() * cw
        has_act = af.sum(dim=-1) > 0
        c_mean = (per_c * af).sum(dim=-1) / af.sum(dim=-1).clamp(min=1.0)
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
        af = act.float()
        has_act = af.sum(dim=-1) > 0
        c_mean = (per_c * af).sum(dim=-1) / af.sum(dim=-1).clamp(min=1.0)
        return torch.where(has_act, 0.5 * full + 0.5 * c_mean, full)

    def _chunked_sisdr(self, est: Tensor, ref: Tensor, cap_db: float = 28.0) -> Tensor:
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
        af = act.float()
        has_act = af.sum(dim=-1) > 0
        c_mean = (per_c * af).sum(dim=-1) / af.sum(dim=-1).clamp(min=1.0)
        return torch.where(has_act, 0.5 * full + 0.5 * c_mean, full)

    def _proj_gain_penalty(self, est: Tensor, ref: Tensor, lo: float = 0.90, hi: float = 1.10, eps: float = 1e-8) -> Tensor:
        """Target-projection gain penalty: a = <est, ref> / ||ref||^2 must stay in [lo, hi]."""
        B, L = ref.shape
        n_c = L // self.chunk_snr
        if n_c == 0:
            return torch.zeros(B, device=est.device, dtype=est.dtype)
        ec = est[:, : n_c * self.chunk_snr].reshape(B, n_c, self.chunk_snr)
        rc = ref[:, : n_c * self.chunk_snr].reshape(B, n_c, self.chunk_snr)
        clip_rms = ref.pow(2).mean(dim=-1, keepdim=True).sqrt()
        rc_rms = rc.pow(2).mean(dim=-1).sqrt()
        act = (rc_rms > 0.15 * clip_rms) & (rc_rms > 1e-4)
        dot = (ec * rc).sum(dim=-1)
        ref_p = rc.pow(2).sum(dim=-1) + eps
        a = dot / ref_p
        pen = F.relu(lo - a) + F.relu(a - hi)
        af = act.float()
        return (pen * af).sum(dim=-1) / af.sum(dim=-1).clamp(min=1.0)

    def _interf_leak_penalty(self, est: Tensor, ref: Tensor, noisy: Tensor, tol: float = 0.03, eps: float = 1e-8) -> Tensor:
        """Direct residual interference projection penalty: drives |<est - ref, interf>| / ||interf||^2 below tol."""
        interf = noisy - ref
        int_p = interf.pow(2).sum(dim=-1)
        has_int = (int_p.sqrt() / (ref.pow(2).sum(dim=-1).sqrt() + 1e-6)) > 0.02
        err = est - ref
        full_a = ((err * interf).sum(dim=-1) / (int_p + eps)).abs()
        full_pen = torch.where(has_int, F.relu(full_a - tol), torch.zeros_like(full_a))
        B, L = ref.shape
        n_c = L // self.chunk_snr
        if n_c == 0:
            return full_pen
        ec = err[:, : n_c * self.chunk_snr].reshape(B, n_c, self.chunk_snr)
        ic = interf[:, : n_c * self.chunk_snr].reshape(B, n_c, self.chunk_snr)
        clip_ip = interf.pow(2).mean(dim=-1, keepdim=True)
        ic_p = ic.pow(2).mean(dim=-1)
        act_i = (ic_p > 0.04 * clip_ip) & (ic_p > 1e-7) & has_int.unsqueeze(-1)
        ca = ((ec * ic).sum(dim=-1) / (ic.pow(2).sum(dim=-1) + eps)).abs()
        c_pen = F.relu(ca - tol)
        af = act_i.float()
        has_act = af.sum(dim=-1) > 0
        c_mean = (c_pen * af).sum(dim=-1) / af.sum(dim=-1).clamp(min=1.0)
        return torch.where(has_act, 0.5 * full_pen + 0.5 * c_mean, full_pen)

    def _pause_hinge(self, est: Tensor, ref: Tensor, noisy: Tensor, target_db: float = 44.0) -> Tensor:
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
        is_pause = (ref_rms < 1e-4) & (x_rms > 0.10 * clip_x_rms) & (x_rms > 1e-3)
        p_hat = ec.pow(2).mean(dim=-1) + 1e-10
        p_in = xc.pow(2).mean(dim=-1) + 1e-10
        rel_db = 10.0 * torch.log10(p_hat / p_in)
        hinge = 0.1 * F.relu(rel_db + target_db)
        pf = is_pause.float()
        return (hinge * pf).sum(dim=-1) / pf.sum(dim=-1).clamp(min=1.0)

    def _transition_loss(
        self,
        eh: Tensor,
        rc: Tensor,
        xn: Tensor,
        onset_mask: Tensor,
        trans_tgt_db: Tensor,
    ) -> Tensor:
        """Fine 128 ms (2048-sample) chunk transition loss with dual-window onset boosting."""
        B, L = eh.shape
        c_len = 2048  # 0.128 s resolution!
        n_c = L // c_len
        ec = eh[:, : n_c * c_len].reshape(B, n_c, c_len)
        rcc = rc[:, : n_c * c_len].reshape(B, n_c, c_len)
        xc = xn[:, : n_c * c_len].reshape(B, n_c, c_len)
        # onset_mask encodes 2.0 on first 128 ms, 1.0 on 128..512 ms, 0.0 elsewhere
        om = onset_mask[:, : n_c * c_len].reshape(B, n_c, c_len).mean(dim=-1)

        ref_rms = rcc.pow(2).mean(dim=-1).sqrt()
        x_rms = xc.pow(2).mean(dim=-1).sqrt()
        clip_ref_rms = rc.pow(2).mean(dim=-1, keepdim=True).sqrt().clamp(min=1e-4)
        clip_x_rms = xn.pow(2).mean(dim=-1, keepdim=True).sqrt().clamp(min=1e-4)

        is_near = (ref_rms > 1e-4) & (ref_rms > 0.08 * clip_ref_rms)
        is_absent_speech = (ref_rms < 1e-4) & (x_rms > 8e-4) & (x_rms > 0.06 * clip_x_rms)
        is_pure_sil = (ref_rms < 1e-4) & (x_rms <= 8e-4)

        # 1. Absent far/med chunks: raised suppression hinge with strong 128ms + 512ms onset boost
        p_in = xc.pow(2).mean(dim=-1) + 1e-10
        p_hat = ec.pow(2).mean(dim=-1) + 1e-8 * p_in + 1e-10
        rel_db = 10.0 * torch.log10(p_hat / p_in)
        sup_hinge = 0.1 * F.relu(rel_db + trans_tgt_db.unsqueeze(-1))
        w_sup = is_absent_speech.float() * (1.0 + 1.5 * om)  # up to 4.0x on first 128ms, 2.5x on 128-512ms!
        l_sup = (sup_hinge * w_sup).sum(dim=-1) / w_sup.sum(dim=-1).clamp(min=1.0)
        has_sup = (is_absent_speech.sum(dim=-1) > 0).float()

        # 2. Active near chunks: rel_rms + target-projection gain guard (2.5x on wake-up!)
        r_rms = _rel_rms(ec, rcc)
        a_proj = (ec * rcc).sum(dim=-1) / (rcc.pow(2).sum(dim=-1) + 1e-8)
        proj_pen = F.relu(0.90 - a_proj) + F.relu(a_proj - 1.10)
        near_chunk = 1.5 * r_rms + 0.65 * proj_pen + 2.0 * F.relu(r_rms - 0.010)
        w_near = is_near.float() * (1.0 + 1.0 * om)
        l_near = (near_chunk * w_near).sum(dim=-1) / w_near.sum(dim=-1).clamp(min=1.0)
        has_near = (is_near.sum(dim=-1) > 0).float()

        # 3. Pure silence chunks: keep below -68 dBFS
        sil_db = 10.0 * torch.log10(p_hat)
        l_sil_c = 0.05 * F.relu(sil_db + 68.0)
        w_sil = is_pure_sil.float()
        l_sil = (l_sil_c * w_sil).sum(dim=-1) / w_sil.sum(dim=-1).clamp(min=1.0)

        denom = (has_sup + has_near).clamp(min=1.0)
        return (1.6 * l_sup * has_sup + 1.0 * l_near * has_near) / denom + 0.2 * l_sil

    def forward(
        self,
        wav_hat: Tensor,
        wav_clean: Tensor,
        wav_noisy: Tensor,
        role: Tensor,
        onset_mask: Tensor,
        trans_tgt_db: Tensor,
    ) -> tp.Tuple[Tensor, tp.Dict[str, float]]:
        with torch.amp.autocast("cuda", enabled=False):
            eh = wav_hat.float()
            rc = wav_clean.float()
            xn = wav_noisy.float()
            om = onset_mask.float()
            tt = trans_tgt_db.float()

            total = eh.sum() * 0.0
            w_sum = 0.0
            stats: tp.Dict[str, float] = {}

            # 1. Exact dry identity (44 dB linear rel_rms hinge + MR-STFT)
            m_dry = role == ROLE_DRY
            if m_dry.any():
                dh = self._dry_hinge(eh[m_dry], rc[m_dry])
                need = (dh > 0).float()
                l_dry = (dh + 0.80 * need * self.mr_stft(eh[m_dry], rc[m_dry])).mean()
                total = total + self.w_dry * l_dry
                w_sum += self.w_dry
                stats["dry"] = float(l_dry.detach())

            # 2. Double-talk overlap (MR-STFT + Equal-Band 3-8 kHz + rel_rms + SI-SDR + ProjGain + InterfLeak + Pause)
            m_ov = role == ROLE_OVERLAP
            if m_ov.any():
                l_ov_t = (
                    1.35 * self.mr_stft(eh[m_ov], rc[m_ov])
                    + self.w_eqband * self.eq_band(eh[m_ov], rc[m_ov])
                    + 0.85 * self._chunked_rel_rms(eh[m_ov], rc[m_ov])
                    + self.w_sisdr * self._chunked_sisdr(eh[m_ov], rc[m_ov], cap_db=28.0)
                    + self.w_proj * self._proj_gain_penalty(eh[m_ov], rc[m_ov])
                    + self.w_pause * self._pause_hinge(eh[m_ov], rc[m_ov], xn[m_ov], target_db=44.0)
                )
                if self.w_leak > 0.0:
                    l_ov_t = l_ov_t + self.w_leak * self._interf_leak_penalty(eh[m_ov], rc[m_ov], xn[m_ov])
                l_ov = l_ov_t.mean()
                total = total + self.w_overlap * l_ov
                w_sum += self.w_overlap
                stats["overlap"] = float(l_ov.detach())

            # 3. Near RIR / Near + Noise (with Equal-Band 3-8 kHz + ProjGain + InterfLeak for clean unseen noise removal!)
            m_oth = (role == ROLE_NEAR_RIR) | (role == ROLE_NEAR_NOISE)
            if m_oth.any():
                l_oth_t = (
                    1.15 * self.mr_stft(eh[m_oth], rc[m_oth])
                    + self.w_eqband * self.eq_band(eh[m_oth], rc[m_oth])
                    + 0.75 * self._chunked_rel_rms(eh[m_oth], rc[m_oth])
                    + self.w_sisdr_noise * self._chunked_sisdr(eh[m_oth], rc[m_oth], cap_db=30.0)
                    + 0.50 * self._proj_gain_penalty(eh[m_oth], rc[m_oth])
                )
                if self.w_leak > 0.0:
                    l_oth_t = l_oth_t + self.w_leak * self._interf_leak_penalty(eh[m_oth], rc[m_oth], xn[m_oth])
                l_oth = l_oth_t.mean()
                total = total + self.w_other_present * l_oth
                w_sum += self.w_other_present
                stats["other"] = float(l_oth.detach())

            # 4. Target-absent (med_only, far_only, noise_only) with raised targets & 128ms/512ms onset boost
            m_abs = (role == ROLE_MED_ONLY) | (role == ROLE_FAR_ONLY) | (role == ROLE_NOISE_ONLY)
            if m_abs.any():
                eh_a = eh[m_abs]
                xn_a = xn[m_abs]
                p_in = xn_a.pow(2).mean(dim=-1) + 1e-10
                p_hat = eh_a.pow(2).mean(dim=-1) + 1e-8 * p_in + 1e-10
                rel_db = 10.0 * torch.log10(p_hat / p_in)
                tgt = torch.where(
                    role[m_abs] == ROLE_MED_ONLY,
                    torch.full_like(rel_db, self.med_target_db),
                    torch.full_like(rel_db, self.far_target_db),
                )
                l_full = 0.1 * F.relu(rel_db + tgt)
                B_a, L_a = eh_a.shape
                c_len = 2048  # 0.128 s chunks
                n_c = L_a // c_len
                ec = eh_a[:, : n_c * c_len].reshape(B_a, n_c, c_len)
                xc = xn_a[:, : n_c * c_len].reshape(B_a, n_c, c_len)
                p_xc = xc.pow(2).mean(dim=-1) + 1e-10
                p_hc = ec.pow(2).mean(dim=-1) + 1e-8 * p_xc + 1e-10
                rel_c = 10.0 * torch.log10(p_hc / p_xc)
                act_x = (p_xc > (0.04 * p_in.unsqueeze(-1))) & (p_xc > 1e-6)
                h_c = 0.1 * F.relu(rel_c + tgt.unsqueeze(-1))
                cw = torch.ones_like(h_c)
                cw[:, :2] = 4.0   # first 256 ms cold-start onset
                cw[:, 2:8] = 2.5  # 256 ms..1.0 s onset window
                af = act_x.float() * cw
                l_c = (h_c * af).sum(dim=-1) / af.sum(dim=-1).clamp(min=1.0)
                l_abs = (0.45 * l_full + 0.55 * l_c).mean()
                total = total + self.w_absent * l_abs
                w_sum += self.w_absent
                stats["absent"] = float(l_abs.detach())

            # 5. Multi-segment transitions (Stage 2)
            m_tr = role == ROLE_TRANSITION
            if m_tr.any():
                l_tr = self._transition_loss(eh[m_tr], rc[m_tr], xn[m_tr], om[m_tr], tt[m_tr]).mean()
                total = total + self.w_transition * l_tr
                w_sum += self.w_transition
                stats["trans"] = float(l_tr.detach())

            if w_sum > 0.0:
                total = total / w_sum
            stats["total"] = float(total.detach())
            return total, stats
