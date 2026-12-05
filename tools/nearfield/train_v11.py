"""v11 AdamP + Clean Single-Scale STFT + Interf-Leak + DISPATCH KD Trainer (Teacher FT & Fast Student KD).

100% commercial pipeline:
- Mode `teacher_ft`: fine-tunes our own commercial `nearfield_v3` (`v5c_ov_polish/00004.pth`, FastEnhancer-LinMask)
  on `rir_train_v8.npz` (real SLR28 far/near rooms + broadband med) + transitions + unseen noise + AdamP.
- Mode `student_kd`: trains zero-lag `v11_fe2ch_c96_r96_silu` / `c88_r96_silu` (0.87x-0.90x Dabing 4T CPU)
  with AdamP + NearFieldV11Loss + DISPATCH Selective Patch KD from our commercial `v11_super_teacher`.
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import shutil
import sys
import time
from pathlib import Path
import typing as tp

import torch
import torch.nn as nn
import torch.nn.functional as F
from torch import Tensor
from torch.utils.data import DataLoader

if "/content/fastenhancer" not in sys.path and Path("/content/fastenhancer").exists():
    sys.path.insert(0, "/content/fastenhancer")

from nearfield_data_v7 import NearFieldV7Config, NearFieldV7Dataset
from nearfield_losses_v6 import (
    ROLE_DRY,
    ROLE_FAR_ONLY,
    ROLE_MED_ONLY,
    ROLE_NEAR_NOISE,
    ROLE_NEAR_RIR,
    ROLE_NOISE_ONLY,
    ROLE_OVERLAP,
    ROLE_TRANSITION,
    _rel_rms,
    _sisdr_hinge,
)
from nearfield_losses_v7 import DispatchPatchKDLoss
from nearfield_models_v7 import ARCH_PRESETS_V7, build_model_v7, clone_model_v7, export_streaming_onnx_v7


V3_TEACHER_KWARGS = dict(
    channels=128,
    kernel_size=[8, 3, 3, 3, 3],
    stride=4,
    rnnformer_kwargs=dict(
        num_blocks=5,
        channels=128,
        freq=48,
        num_heads=4,
        eps=1.0e-5,
        positional_embedding="train",
        attn_bias=False,
        post_act=False,
        pre_norm=False,
        p_dropout=0.0,
    ),
    pre_post_init="linear_fixed",
    n_fft=512,
    hop_size=256,
    win_size=512,
    window="hann",
    stft_normalized=False,
    mask=None,
    activation="SiLU",
    activation_kwargs=dict(inplace=True),
    input_compression=0.3,
    normalize_final_conv=True,
    weight_norm=True,
    resnet=False,
)


def make_fe_kwargs(num_blocks: int = 5, enc_layers: int = 4) -> tp.Dict[str, tp.Any]:
    kw = copy.deepcopy(V3_TEACHER_KWARGS)
    kw["kernel_size"] = [8] + [3] * int(enc_layers)
    kw["rnnformer_kwargs"]["num_blocks"] = int(num_blocks)
    return kw


def build_v3_teacher(num_blocks: int = 5, enc_layers: int = 4) -> nn.Module:
    from fastenhancer_linmask_model import Model
    return Model(**make_fe_kwargs(num_blocks=num_blocks, enc_layers=enc_layers))


def load_pruned_fe_warmstart(student: nn.Module, teacher_sd: tp.Dict[str, Tensor], num_blocks: int = 3, enc_layers: int = 2) -> None:
    """100% matched warm-start from 5-block 4-layer commercial teacher into (num_blocks, enc_layers) FastEnhancer."""
    if num_blocks == 3:
        blk_map = {0: 0, 1: 2, 2: 4}
    elif num_blocks == 4:
        blk_map = {0: 0, 1: 1, 2: 3, 3: 4}
    else:
        blk_map = {i: i for i in range(num_blocks)}
    t_dec_offset = 4 - int(enc_layers)
    new_sd = {}
    for k, v in student.state_dict().items():
        if k.startswith("rf_block."):
            parts = k.split(".")
            ti = blk_map[int(parts[1])]
            tk = f"rf_block.{ti}." + ".".join(parts[2:])
            new_sd[k] = teacher_sd[tk].clone()
        elif k.startswith("decoder."):
            parts = k.split(".")
            ti = int(parts[1]) + t_dec_offset
            tk = f"decoder.{ti}." + ".".join(parts[2:])
            new_sd[k] = teacher_sd[tk].clone()
        elif k in teacher_sd and teacher_sd[k].shape == v.shape:
            new_sd[k] = teacher_sd[k].clone()
        else:
            raise KeyError(f"Unmapped warm-start key: {k} shape={tuple(v.shape)}")
    student.load_state_dict(new_sd, strict=True)


def clone_any(model: nn.Module, is_fe: bool, num_blocks: int = 5, enc_layers: int = 4) -> nn.Module:
    if is_fe:
        c = build_v3_teacher(num_blocks=num_blocks, enc_layers=enc_layers)
        c.load_state_dict(model.state_dict(), strict=True)
        return c
    return clone_model_v7(model)


def build_exact_hann_stft_matrices(n_fft: int = 512) -> tp.Tuple[Tensor, Tensor]:
    """Exact periodic Hann analysis + torch.istft-matched overlap-add synthesis matrices."""
    hop = n_fft // 2
    win_a = torch.hann_window(n_fft, periodic=True, dtype=torch.float64)
    w_sq = win_a[:hop].pow(2) + win_a[hop:].pow(2)
    win_s = win_a / w_sq.repeat(2)
    n = torch.arange(n_fft, dtype=torch.float64)
    k = torch.arange(n_fft // 2 + 1, dtype=torch.float64)
    ang = 2.0 * math.pi * n[:, None] * k[None, :] / float(n_fft)
    cos_m = torch.cos(ang)
    sin_m = torch.sin(ang)

    W_stft = torch.zeros(n_fft, n_fft + 1, dtype=torch.float64)
    W_stft[:, :hop] = win_a[:, None] * cos_m[:, :hop]
    W_stft[:, hop:n_fft] = -win_a[:, None] * sin_m[:, :hop]
    W_stft[:, n_fft:n_fft + 1] = win_a[:, None] * cos_m[:, hop:hop + 1]

    scale = torch.full((hop + 1,), 2.0 / float(n_fft), dtype=torch.float64)
    scale[0] = 1.0 / float(n_fft)
    scale[hop] = 1.0 / float(n_fft)

    W_istft = torch.zeros(n_fft + 1, n_fft, dtype=torch.float64)
    W_istft[:hop, :] = (scale[:hop, None] * cos_m[:, :hop].T) * win_s[None, :]
    W_istft[hop:n_fft, :] = -(scale[:hop, None] * sin_m[:, :hop].T) * win_s[None, :]
    W_istft[n_fft:n_fft + 1, :] = (scale[hop:hop + 1, None] * cos_m[:, hop:hop + 1].T) * win_s[None, :]
    return W_stft.float(), W_istft.float()


def export_v3_teacher_onnx(model: nn.Module, onnx_path: str, num_blocks: int = 5, enc_layers: int = 4, simplify: bool = True) -> tp.Dict[str, tp.Any]:
    import onnx
    from fastenhancer_linmask_model import ONNXModel

    kw = make_fe_kwargs(num_blocks=num_blocks, enc_layers=enc_layers)
    m_ref = model.to("cpu").eval()
    m_exp = ONNXModel(**kw).eval()
    m_exp.load_state_dict(m_ref.state_dict(), strict=False)
    m_exp.remove_weight_reparameterizations()
    m_exp.flatten_parameters()
    W_stft, W_istft = build_exact_hann_stft_matrices(512)

    class _Wrap(nn.Module):
        def __init__(self, net, ws, wi):
            super().__init__()
            self.net = net
            self.register_buffer("W_stft", ws)
            self.register_buffer("W_istft", wi)

        def forward(self, wav_in: Tensor, *caches: Tensor):
            c_wav, c_ola = caches[0], caches[1]
            rf_in = caches[2:]
            frame = torch.cat([c_wav, wav_in], dim=1)
            sf = torch.matmul(frame, self.W_stft)
            re = sf[:, :256]
            im = sf[:, 256:512]
            nyq = sf[:, 512:513]
            spec_pad = torch.cat([
                torch.stack([re, im], dim=-1),
                torch.stack([nyq, torch.zeros_like(nyq)], dim=-1),
            ], dim=1).unsqueeze(2)  # [B, 257, 1, 2]
            spec_hat, *rf_out = self.net(spec_pad, *rf_in)
            sh = spec_hat[:, :256, 0, :]
            nyq_out = spec_hat[:, 256:257, 0, 0]
            sh_flat = torch.cat([sh[..., 0], sh[..., 1], nyq_out], dim=-1)
            y_frame = torch.matmul(sh_flat, self.W_istft)
            wav_out = c_ola + y_frame[:, :256]
            new_ola = y_frame[:, 256:]
            return (wav_out, wav_in, new_ola, *rf_out)

    w = _Wrap(m_exp, W_stft, W_istft).eval()
    z = torch.zeros(1, 256, dtype=torch.float32)
    caches = [torch.zeros(1, 256), torch.zeros(1, 256)] + m_exp.initialize_cache(z)
    in_names = ["wav_in"] + [f"cache_in_{i}" for i in range(len(caches))]
    out_names = ["wav_out"] + [f"cache_out_{i}" for i in range(len(caches))]
    with torch.no_grad():
        torch.onnx.export(
            w, (z, *caches), onnx_path,
            input_names=in_names, output_names=out_names,
            opset_version=17, do_constant_folding=True, dynamo=False,
        )
    om = onnx.load(onnx_path)
    if simplify:
        try:
            import onnxsim
            om_s, ok = onnxsim.simplify(om)
            if ok:
                om = om_s
        except Exception as e:
            print(f"  [export] onnxsim skipped: {e}", flush=True)
    if om.ir_version > 9:
        om.ir_version = 9
    onnx.save(om, onnx_path)
    return {"nodes": len(om.graph.node), "ir_version": om.ir_version}


class NearFieldV11Loss(nn.Module):
    """Clean single-scale 512-pt STFT + SI-SDR + Asymmetric Under-Est + Gentle Interf-Leak + Transitions."""

    def __init__(
        self,
        w_dry: float = 0.13,
        w_overlap: float = 0.52,
        w_near_rir: float = 0.08,
        w_near_noise: float = 0.12,
        w_absent: float = 0.08,
        w_transition: float = 0.07,
        dry_target_db: float = 42.0,
        med_target_db: float = 28.0,
        far_target_db: float = 50.0,
        w_sisdr: float = 0.80,
        w_sisdr_noise: float = 0.90,
        w_sisdr_dry: float = 0.0,
        w_sisdr_nr: float = 0.0,
        w_under: float = 0.12,
        w_leak_ov: float = 0.28,
        w_leak_noise: float = 0.45,
        w_pause: float = 0.30,
        chunk_snr_samples: int = 8192,
        chunk_sisdr_samples: int = 16384,
    ):
        super().__init__()
        self.register_buffer("win", torch.hann_window(512, periodic=True))
        self.w_dry = float(w_dry)
        self.w_overlap = float(w_overlap)
        self.w_near_rir = float(w_near_rir)
        self.w_near_noise = float(w_near_noise)
        self.w_absent = float(w_absent)
        self.w_transition = float(w_transition)
        self.dry_target_db = float(dry_target_db)
        self.med_target_db = float(med_target_db)
        self.far_target_db = float(far_target_db)
        self.w_sisdr = float(w_sisdr)
        self.w_sisdr_noise = float(w_sisdr_noise)
        self.w_sisdr_dry = float(w_sisdr_dry)
        self.w_sisdr_nr = float(w_sisdr_nr)
        self.w_under = float(w_under)
        self.w_leak_ov = float(w_leak_ov)
        self.w_leak_noise = float(w_leak_noise)
        self.w_pause = float(w_pause)
        self.chunk_snr = int(chunk_snr_samples)
        self.chunk_sisdr = int(chunk_sisdr_samples)

    def _stft512_loss(self, wav_hat: Tensor, wav_ref: Tensor) -> Tensor:
        sh = torch.stft(wav_hat, n_fft=512, hop_length=256, win_length=512, window=self.win, return_complex=True)[:, :-1, :]
        sr = torch.stft(wav_ref, n_fft=512, hop_length=256, win_length=512, window=self.win, return_complex=True)[:, :-1, :]
        mh = sh.abs().clamp(min=1e-7)
        mr = sr.abs().clamp(min=1e-7)
        ch = sh * mh.pow(-0.7)
        cr = sr * mr.pow(-0.7)
        mhc = mh.pow(0.3)
        mrc = mr.pow(0.3)
        ref_c = (cr.real.pow(2) + cr.imag.pow(2)).sum(dim=(1, 2)).clamp(min=1e-5)
        diff_c = ch - cr
        cplx_e = (diff_c.real.pow(2) + diff_c.imag.pow(2)).sum(dim=(1, 2)) / ref_c
        mag_e = (mhc - mrc).pow(2).sum(dim=(1, 2)) / mrc.pow(2).sum(dim=(1, 2)).clamp(min=1e-5)
        return 0.70 * mag_e + 0.30 * cplx_e

    def _dry_hinge(self, est: Tensor, ref: Tensor, target_db: float) -> Tensor:
        thresh = 10.0 ** (-target_db / 20.0)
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
        cw[:, 0] = 3.0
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

    def _under_est(self, est: Tensor, ref: Tensor, tol_db: float = 1.5, eps: float = 1e-8) -> Tensor:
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

    def _interf_leak(self, est: Tensor, ref: Tensor, noisy: Tensor, tol: float = 0.03, eps: float = 1e-8) -> Tensor:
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

    def _pause_hinge(self, est: Tensor, ref: Tensor, noisy: Tensor, target_db: float = 40.0) -> Tensor:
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

    def _transition_loss(self, eh: Tensor, rc: Tensor, xn: Tensor, om: Tensor, tt: Tensor) -> Tensor:
        B, L = eh.shape
        c_len = 2048
        n_c = L // c_len
        ec = eh[:, : n_c * c_len].reshape(B, n_c, c_len)
        rcc = rc[:, : n_c * c_len].reshape(B, n_c, c_len)
        xc = xn[:, : n_c * c_len].reshape(B, n_c, c_len)
        omc = om[:, : n_c * c_len].reshape(B, n_c, c_len).mean(dim=-1)
        ref_rms = rcc.pow(2).mean(dim=-1).sqrt()
        x_rms = xc.pow(2).mean(dim=-1).sqrt()
        clip_ref = rc.pow(2).mean(dim=-1, keepdim=True).sqrt().clamp(min=1e-4)
        clip_x = xn.pow(2).mean(dim=-1, keepdim=True).sqrt().clamp(min=1e-4)
        is_near = (ref_rms > 1e-4) & (ref_rms > 0.08 * clip_ref)
        is_abs = (ref_rms < 1e-4) & (x_rms > 8e-4) & (x_rms > 0.06 * clip_x)
        is_sil = (ref_rms < 1e-4) & (x_rms <= 8e-4)

        p_in = xc.pow(2).mean(dim=-1) + 1e-10
        p_hat = ec.pow(2).mean(dim=-1) + 1e-8 * p_in + 1e-10
        rel_db = 10.0 * torch.log10(p_hat / p_in)
        sup_hinge = 0.1 * F.relu(rel_db + tt.unsqueeze(-1))
        w_sup = is_abs.float() * (1.0 + 1.5 * omc)
        l_sup = (sup_hinge * w_sup).sum(dim=-1) / w_sup.sum(dim=-1).clamp(min=1.0)
        has_sup = (is_abs.sum(dim=-1) > 0).float()

        r_rms = _rel_rms(ec, rcc)
        a_proj = (ec * rcc).sum(dim=-1) / (rcc.pow(2).sum(dim=-1) + 1e-8)
        proj_pen = F.relu(0.90 - a_proj) + F.relu(a_proj - 1.10)
        near_c = 1.5 * r_rms + 0.55 * proj_pen + 2.0 * F.relu(r_rms - 0.010)
        w_near = is_near.float() * (1.0 + 1.0 * omc)
        l_near = (near_c * w_near).sum(dim=-1) / w_near.sum(dim=-1).clamp(min=1.0)
        has_near = (is_near.sum(dim=-1) > 0).float()

        sil_db = 10.0 * torch.log10(p_hat)
        l_sil = (0.05 * F.relu(sil_db + 68.0) * is_sil.float()).sum(dim=-1) / is_sil.float().sum(dim=-1).clamp(min=1.0)
        denom = (has_sup + has_near).clamp(min=1.0)
        return (1.6 * l_sup * has_sup + 1.0 * l_near * has_near) / denom + 0.2 * l_sil

    def forward(self, wav_hat: Tensor, wav_clean: Tensor, wav_noisy: Tensor, role: Tensor, onset_mask: Tensor, trans_tgt_db: Tensor):
        with torch.amp.autocast("cuda", enabled=False):
            eh = wav_hat.float()
            rc = wav_clean.float()
            xn = wav_noisy.float()
            om = onset_mask.float()
            tt = trans_tgt_db.float()
            total = eh.sum() * 0.0
            w_sum = 0.0
            stats: tp.Dict[str, float] = {}

            m_dry = role == ROLE_DRY
            if m_dry.any():
                dh = self._dry_hinge(eh[m_dry], rc[m_dry], self.dry_target_db)
                need = (dh > 0).float()
                l_dry_t = dh + 0.80 * need * self._stft512_loss(eh[m_dry], rc[m_dry])
                if self.w_sisdr_dry > 0.0:
                    l_dry_t = l_dry_t + self.w_sisdr_dry * self._chunked_sisdr(eh[m_dry], rc[m_dry], cap_db=44.0)
                l_dry = l_dry_t.mean()
                total = total + self.w_dry * l_dry
                w_sum += self.w_dry
                stats["dry"] = float(l_dry.detach())

            m_nr = role == ROLE_NEAR_RIR
            if m_nr.any():
                l_nr_t = (
                    self._dry_hinge(eh[m_nr], rc[m_nr], 38.0)
                    + 1.00 * self._stft512_loss(eh[m_nr], rc[m_nr])
                    + 0.75 * self._chunked_rel_rms(eh[m_nr], rc[m_nr])
                )
                if self.w_sisdr_nr > 0.0:
                    l_nr_t = l_nr_t + self.w_sisdr_nr * self._chunked_sisdr(eh[m_nr], rc[m_nr], cap_db=36.0)
                l_nr = l_nr_t.mean()
                total = total + self.w_near_rir * l_nr
                w_sum += self.w_near_rir
                stats["near"] = float(l_nr.detach())

            m_ov = role == ROLE_OVERLAP
            if m_ov.any():
                l_ov = (
                    1.50 * self._stft512_loss(eh[m_ov], rc[m_ov])
                    + 0.90 * self._chunked_rel_rms(eh[m_ov], rc[m_ov])
                    + self.w_sisdr * self._chunked_sisdr(eh[m_ov], rc[m_ov], cap_db=28.0)
                    + self.w_under * self._under_est(eh[m_ov], rc[m_ov])
                    + self.w_leak_ov * self._interf_leak(eh[m_ov], rc[m_ov], xn[m_ov], tol=0.03)
                    + self.w_pause * self._pause_hinge(eh[m_ov], rc[m_ov], xn[m_ov], target_db=40.0)
                ).mean()
                total = total + self.w_overlap * l_ov
                w_sum += self.w_overlap
                stats["overlap"] = float(l_ov.detach())

            m_ns = role == ROLE_NEAR_NOISE
            if m_ns.any():
                l_ns = (
                    1.40 * self._stft512_loss(eh[m_ns], rc[m_ns])
                    + 0.85 * self._chunked_rel_rms(eh[m_ns], rc[m_ns])
                    + self.w_sisdr_noise * self._chunked_sisdr(eh[m_ns], rc[m_ns], cap_db=30.0)
                    + self.w_under * self._under_est(eh[m_ns], rc[m_ns])
                    + self.w_leak_noise * self._interf_leak(eh[m_ns], rc[m_ns], xn[m_ns], tol=0.025)
                ).mean()
                total = total + self.w_near_noise * l_ns
                w_sum += self.w_near_noise
                stats["noise"] = float(l_ns.detach())

            m_abs = (role == ROLE_MED_ONLY) | (role == ROLE_FAR_ONLY) | (role == ROLE_NOISE_ONLY)
            if m_abs.any():
                eh_a, xn_a = eh[m_abs], xn[m_abs]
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
                c_len = 2048
                n_c = L_a // c_len
                ec = eh_a[:, : n_c * c_len].reshape(B_a, n_c, c_len)
                xc = xn_a[:, : n_c * c_len].reshape(B_a, n_c, c_len)
                p_xc = xc.pow(2).mean(dim=-1) + 1e-10
                p_hc = ec.pow(2).mean(dim=-1) + 1e-8 * p_xc + 1e-10
                rel_c = 10.0 * torch.log10(p_hc / p_xc)
                act_x = (p_xc > (0.04 * p_in.unsqueeze(-1))) & (p_xc > 1e-6)
                h_c = 0.1 * F.relu(rel_c + tgt.unsqueeze(-1))
                cw = torch.ones_like(h_c)
                cw[:, :2] = 4.0
                cw[:, 2:8] = 2.5
                af = act_x.float() * cw
                l_c = (h_c * af).sum(dim=-1) / af.sum(dim=-1).clamp(min=1.0)
                l_abs = (0.45 * l_full + 0.55 * l_c).mean()
                total = total + self.w_absent * l_abs
                w_sum += self.w_absent
                stats["absent"] = float(l_abs.detach())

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


class ModelEMA:
    def __init__(self, model: nn.Module, is_v3_teacher: bool, decay: float = 0.995, num_blocks: int = 5, enc_layers: int = 4):
        self.decay = float(decay)
        self.ema = clone_any(model, is_v3_teacher, num_blocks=num_blocks, enc_layers=enc_layers).to(next(model.parameters()).device).eval()
        for p in self.ema.parameters():
            p.requires_grad_(False)
        self.updates = 0

    @torch.no_grad()
    def update(self, model: nn.Module) -> None:
        self.updates += 1
        d = min(self.decay, (1.0 + self.updates) / (10.0 + self.updates))
        msd = model.state_dict()
        for k, v in self.ema.state_dict().items():
            if v.dtype.is_floating_point:
                v.mul_(d).add_(msd[k].detach().to(v.dtype), alpha=1.0 - d)
            else:
                v.copy_(msd[k])


@torch.no_grad()
def recalibrate_bn(model: nn.Module, loader: DataLoader, device: torch.device, max_batches: int = 16) -> None:
    bn_mods = [m for m in model.modules() if isinstance(m, nn.BatchNorm1d)]
    if not bn_mods or max_batches <= 0:
        return
    for m in bn_mods:
        m.reset_running_stats()
        m.momentum = None
    model.train()
    for i, batch in enumerate(loader):
        if i >= max_batches:
            break
        noisy = batch[0].to(device, non_blocking=True)
        with torch.amp.autocast("cuda", dtype=torch.float16):
            model(noisy)
    model.eval()
    for m in bn_mods:
        m.momentum = 0.1


def make_optimizer(model: nn.Module, lr: float, weight_decay: float, use_adamp: bool):
    if use_adamp:
        from optim import AdamP
        no_wd, proj_params = [], []
        for n, p in model.named_parameters():
            if not p.requires_grad:
                continue
            if n.endswith(".bias") or ".bn." in n or "scale" in n or "original0" in n or p.ndim <= 1:
                no_wd.append(p)
            else:
                proj_params.append(p)
        return AdamP(
            [
                {"params": proj_params, "weight_decay": weight_decay, "projection": "auto"},
                {"params": no_wd, "weight_decay": 0.0, "projection": "disabled"},
            ],
            lr=lr, betas=(0.95, 0.999), wd_ratio=1.0,
        )
    return torch.optim.AdamW(model.parameters(), lr=lr, betas=(0.9, 0.98), weight_decay=weight_decay)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", required=True, choices=["teacher_ft", "student_kd", "pruned_fe_kd"])
    ap.add_argument("--arch", default="v11_fe2ch_c96_r96_silu")
    ap.add_argument("--num-blocks", type=int, default=3)
    ap.add_argument("--enc-layers", type=int, default=2)
    ap.add_argument("--fp32", action="store_true")
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--drive-backup-dir", default="")
    ap.add_argument("--data-root", default="/content/data")
    ap.add_argument("--rir-train", default="/content/data/rir_train_v7.npz")
    ap.add_argument("--rir-valid", default="/content/data/rir_valid_v7.npz")
    ap.add_argument("--resume", default="")
    ap.add_argument("--teacher-ckpt", default="")
    ap.add_argument("--kd-weight", type=float, default=0.45)
    ap.add_argument("--kd-end-weight", type=float, default=0.04)
    ap.add_argument("--epochs", type=int, default=12)
    ap.add_argument("--batch-size", type=int, default=18)
    ap.add_argument("--train-samples", type=int, default=8000)
    ap.add_argument("--valid-samples", type=int, default=480)
    ap.add_argument("--segment", type=int, default=98304)
    ap.add_argument("--lr", type=float, default=2.2e-4)
    ap.add_argument("--weight-decay", type=float, default=0.01)
    ap.add_argument("--warmup-epochs", type=float, default=1.0)
    ap.add_argument("--ema-decay", type=float, default=0.994)
    ap.add_argument("--num-workers", type=int, default=6)
    ap.add_argument("--export-every", type=int, default=4)
    ap.add_argument("--cfg-overrides", default="{}")
    ap.add_argument("--loss-overrides", default="{}")
    ap.add_argument("--no-adamp", action="store_true")
    ap.add_argument("--seed", type=int, default=1101)
    args = ap.parse_args()

    torch.manual_seed(args.seed)
    torch.backends.cuda.matmul.allow_tf32 = True
    torch.backends.cudnn.allow_tf32 = True
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    out_dir = Path(args.out_dir) / args.run_name
    out_dir.mkdir(parents=True, exist_ok=True)
    drive_dir = Path(args.drive_backup_dir) / args.run_name if args.drive_backup_dir else None
    if drive_dir:
        drive_dir.mkdir(parents=True, exist_ok=True)

    data_root = Path(args.data_root)
    speech_dirs = [str(data_root / d) for d in ("aishell3", "vctk", "librittsr") if (data_root / d).exists()]
    noise_dirs = [str(data_root / d) for d in ("musan_noise", "dns_freesound") if (data_root / d).exists()]

    cfg = NearFieldV7Config.for_stage(2, segment=args.segment)
    for k, v in json.loads(args.cfg_overrides).items():
        setattr(cfg, k, v)

    train_ds = NearFieldV7Dataset(speech_dirs, noise_dirs, args.rir_train, cfg, length=args.train_samples, mode="train", seed=args.seed)
    valid_ds = NearFieldV7Dataset(speech_dirs, noise_dirs, args.rir_valid, cfg, length=args.valid_samples, mode="valid", seed=args.seed + 999)
    train_loader = DataLoader(train_ds, batch_size=args.batch_size, shuffle=False, num_workers=args.num_workers, pin_memory=True, drop_last=True, persistent_workers=True, prefetch_factor=2)
    valid_loader = DataLoader(valid_ds, batch_size=args.batch_size, shuffle=False, num_workers=max(1, args.num_workers // 2), pin_memory=True, drop_last=False)

    is_fe = args.mode in ("teacher_ft", "pruned_fe_kd")
    fe_nb = 5 if args.mode == "teacher_ft" else args.num_blocks
    fe_el = 4 if args.mode == "teacher_ft" else args.enc_layers
    model = build_v3_teacher(num_blocks=fe_nb, enc_layers=fe_el).to(device) if is_fe else build_model_v7(args.arch).to(device)
    print(f"[v11] mode={args.mode} arch={f'fe_C128_b{fe_nb}_L{fe_el}' if is_fe else args.arch} fp32={args.fp32} params={sum(p.numel() for p in model.parameters()):,}", flush=True)

    if args.resume and Path(args.resume).exists():
        ck = torch.load(args.resume, map_location="cpu", weights_only=False)
        sd = ck.get("ema", ck.get("model", ck))
        if args.mode == "pruned_fe_kd" and "rf_block.4.rnn_fc.weight" in sd:
            load_pruned_fe_warmstart(model, sd, num_blocks=fe_nb, enc_layers=fe_el)
            print(f"[v11] 100% warm-started pruned fe_C128_b{fe_nb}_L{fe_el} from 5-block teacher {args.resume}", flush=True)
        else:
            model.load_state_dict(sd, strict=True)
            print(f"[v11] Loaded initial weights from {args.resume}", flush=True)

    teacher = None
    kd_crit = None
    if args.mode in ("student_kd", "pruned_fe_kd") and args.teacher_ckpt and Path(args.teacher_ckpt).exists():
        teacher = build_v3_teacher(num_blocks=5, enc_layers=4).to(device).eval()
        t_ck = torch.load(args.teacher_ckpt, map_location="cpu", weights_only=False)
        teacher.load_state_dict(t_ck.get("ema", t_ck.get("model", t_ck)), strict=True)
        for p in teacher.parameters():
            p.requires_grad_(False)
        recalibrate_bn(teacher, train_loader, device, max_batches=12)
        teacher.eval()
        kd_crit = DispatchPatchKDLoss().to(device)
        print(f"[v11 KD] Loaded commercial v3/v11 super-teacher from {args.teacher_ckpt} (w={args.kd_weight}->{args.kd_end_weight})", flush=True)

    criterion = NearFieldV11Loss(**json.loads(args.loss_overrides)).to(device)
    optimizer = make_optimizer(model, lr=args.lr, weight_decay=args.weight_decay, use_adamp=(not args.no_adamp))
    print(f"[v11 opt] {type(optimizer).__name__} lr={args.lr} wd={args.weight_decay}", flush=True)

    steps_per_epoch = len(train_loader)
    total_steps = args.epochs * steps_per_epoch
    warmup_steps = int(args.warmup_epochs * steps_per_epoch)

    def lr_lambda(step: int) -> float:
        if step < warmup_steps:
            return float(step + 1) / float(max(1, warmup_steps))
        prog = min(max(float(step - warmup_steps) / float(max(1, total_steps - warmup_steps)), 0.0), 1.0)
        return 0.02 + 0.5 * 0.98 * (1.0 + math.cos(math.pi * prog))

    scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, lr_lambda)
    use_amp = not args.fp32
    scaler = torch.amp.GradScaler("cuda", enabled=use_amp)
    ema = ModelEMA(model, is_v3_teacher=is_fe, decay=args.ema_decay, num_blocks=fe_nb, enc_layers=fe_el)

    best_val = 1e9
    history = []
    global_step = 0

    for epoch in range(1, args.epochs + 1):
        t0 = time.perf_counter()
        model.train()
        tr_sums: tp.Dict[str, float] = {}
        tr_cnts: tp.Dict[str, int] = {}

        for step, (noisy, clean, role, onset_mask, trans_tgt_db) in enumerate(train_loader, 1):
            global_step += 1
            noisy = noisy.to(device, non_blocking=True)
            clean = clean.to(device, non_blocking=True)
            role = role.to(device, non_blocking=True)
            onset_mask = onset_mask.to(device, non_blocking=True)
            trans_tgt_db = trans_tgt_db.to(device, non_blocking=True)

            optimizer.zero_grad(set_to_none=True)
            with torch.amp.autocast("cuda", dtype=torch.float16, enabled=use_amp):
                wav_hat, _ = model(noisy)
            loss, stats = criterion(wav_hat, clean, noisy, role, onset_mask, trans_tgt_db)

            if teacher is not None and kd_crit is not None:
                prog = min(1.0, float(global_step) / float(max(1, total_steps)))
                w_kd = args.kd_weight + (args.kd_end_weight - args.kd_weight) * prog
                if w_kd > 1e-5:
                    m_pres = (role == ROLE_OVERLAP) | (role == ROLE_NEAR_NOISE) | (role == ROLE_NEAR_RIR)
                    if m_pres.any():
                        with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.float16):
                            wav_t, _ = teacher(noisy[m_pres])
                        with torch.amp.autocast("cuda", enabled=False):
                            l_kd = kd_crit(wav_hat[m_pres].float(), wav_t.float(), clean[m_pres].float()).mean()
                        loss = loss + w_kd * l_kd
                        stats["kd"] = float(l_kd.detach())

            if not torch.isfinite(loss):
                print(f"  [WARN] non-finite loss ep={epoch} step={step}", flush=True)
                continue
            if use_amp:
                scaler.scale(loss).backward()
                scaler.unscale_(optimizer)
                torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
                scaler.step(optimizer)
                scaler.update()
            else:
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
                optimizer.step()
            scheduler.step()
            ema.update(model)

            for k, v in stats.items():
                tr_sums[k] = tr_sums.get(k, 0.0) + v
                tr_cnts[k] = tr_cnts.get(k, 0) + 1

            if step % 64 == 0 or step == steps_per_epoch:
                lr_now = optimizer.param_groups[0]["lr"]
                print(
                    f"  ep {epoch:02d}/{args.epochs} step {step:03d}/{steps_per_epoch} | "
                    f"lr={lr_now:.2e} tot={tr_sums.get('total',0)/max(1,tr_cnts.get('total',1)):.4f} "
                    f"ov={tr_sums.get('overlap',0)/max(1,tr_cnts.get('overlap',1)):.4f} "
                    f"ns={tr_sums.get('noise',0)/max(1,tr_cnts.get('noise',1)):.4f} "
                    f"abs={tr_sums.get('absent',0)/max(1,tr_cnts.get('absent',1)):.4f} "
                    f"tr={tr_sums.get('trans',0)/max(1,tr_cnts.get('trans',1)):.4f}",
                    flush=True,
                )

        ema.ema.eval()
        va_sums: tp.Dict[str, float] = {}
        va_cnts: tp.Dict[str, int] = {}
        with torch.no_grad():
            for noisy, clean, role, onset_mask, trans_tgt_db in valid_loader:
                noisy = noisy.to(device, non_blocking=True)
                clean = clean.to(device, non_blocking=True)
                role = role.to(device, non_blocking=True)
                onset_mask = onset_mask.to(device, non_blocking=True)
                trans_tgt_db = trans_tgt_db.to(device, non_blocking=True)
                with torch.amp.autocast("cuda", dtype=torch.float16, enabled=use_amp):
                    wav_hat, _ = ema.ema(noisy)
                _, stats = criterion(wav_hat, clean, noisy, role, onset_mask, trans_tgt_db)
                for k, v in stats.items():
                    va_sums[k] = va_sums.get(k, 0.0) + v
                    va_cnts[k] = va_cnts.get(k, 0) + 1

        dt = time.perf_counter() - t0
        tr_avg = {k: round(tr_sums[k] / max(1, tr_cnts[k]), 4) for k in tr_sums}
        va_avg = {k: round(va_sums[k] / max(1, va_cnts[k]), 4) for k in va_sums}
        val_tot = va_avg.get("total", 1e9)
        print(
            f"[EP {epoch:02d}/{args.epochs}] {dt:.1f}s | "
            f"TR tot={tr_avg.get('total',0):.4f} (dry={tr_avg.get('dry',0):.3f} nr={tr_avg.get('near',0):.3f} ov={tr_avg.get('overlap',0):.3f} ns={tr_avg.get('noise',0):.3f} abs={tr_avg.get('absent',0):.3f} tr={tr_avg.get('trans',0):.3f}) | "
            f"VA tot={val_tot:.4f} (dry={va_avg.get('dry',0):.3f} nr={va_avg.get('near',0):.3f} ov={va_avg.get('overlap',0):.3f} ns={va_avg.get('noise',0):.3f} abs={va_avg.get('absent',0):.3f} tr={va_avg.get('trans',0):.3f})",
            flush=True,
        )
        history.append({"epoch": epoch, "sec": round(dt, 1), "train": tr_avg, "valid": va_avg})
        (out_dir / "history.json").write_text(json.dumps(history, indent=2), encoding="utf-8")

        ckpt = {"epoch": epoch, "mode": args.mode, "arch": args.arch, "model": model.state_dict(), "ema": ema.ema.state_dict(), "best_val": min(best_val, val_tot)}
        torch.save(ckpt, out_dir / "latest.pt")
        if val_tot < best_val:
            best_val = val_tot
            torch.save(ckpt, out_dir / "best.pt")
            if drive_dir:
                shutil.copy2(out_dir / "best.pt", drive_dir / "best.pt")

        if (epoch % args.export_every == 0) or (epoch == args.epochs):
            torch.save(ckpt, out_dir / f"ep{epoch:02d}.pt")
            em_copy = clone_any(ema.ema, is_fe, num_blocks=fe_nb, enc_layers=fe_el).to(device)
            recalibrate_bn(em_copy, train_loader, device, max_batches=16)
            onnx_p = str(out_dir / f"{args.run_name}_e{epoch:02d}_ema.onnx")
            info = export_v3_teacher_onnx(em_copy, onnx_p, num_blocks=fe_nb, enc_layers=fe_el) if is_fe else export_streaming_onnx_v7(em_copy, onnx_p, opset=17, simplify=True, verify_stream=True)
            print(f"  [export] {Path(onnx_p).name} | {info}", flush=True)
            if drive_dir:
                shutil.copy2(onnx_p, drive_dir / Path(onnx_p).name)

    # Export best EMA
    bck = torch.load(out_dir / "best.pt", map_location="cpu", weights_only=False)
    best_m = clone_any(model, is_fe, num_blocks=fe_nb, enc_layers=fe_el).to(device)
    best_m.load_state_dict(bck["ema"], strict=True)
    recalibrate_bn(best_m, train_loader, device, max_batches=16)
    best_onnx = str(out_dir / f"{args.run_name}_best_ema.onnx")
    info = export_v3_teacher_onnx(best_m, best_onnx, num_blocks=fe_nb, enc_layers=fe_el) if is_fe else export_streaming_onnx_v7(best_m, best_onnx, opset=17, simplify=True, verify_stream=True)
    print(f"  [export] {Path(best_onnx).name} | {info}", flush=True)
    if drive_dir:
        shutil.copy2(best_onnx, drive_dir / Path(best_onnx).name)
        shutil.copy2(out_dir / "history.json", drive_dir / "history.json")
    print(f"[DONE] {args.run_name} complete! Best valid total={best_val:.4f}", flush=True)


if __name__ == "__main__":
    main()
