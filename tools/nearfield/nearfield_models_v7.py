"""v7 Ultra-Fast High-Resolution Folded-BN Streaming Near-Field Architectures (16 kHz, hop=256, delay=256).

Key innovations over v6:
1. 8-Channel Causal Acoustic Physics Features (`AcousticPhysicsV7`):
   - [Re_c, Im_c, Re_n, Im_n, dM_fast, dM_slow, mod_fast, mod_slow]
   - Adds scale-invariant amplitude modulation index `(mag_c - ema_raw) / (mag_c + ema_raw + 1e-5)`
     at fast (37 ms) and slow (192 ms) timescales, directly exposing direct-speech attack peaks
     vs exponential reverb decay tails vs stationary noise, with exact 0 on silence.
2. High-Resolution Balanced/Linear Frequency Projection (F=36..48 for students, F=64 for teacher):
   - Allocates 50-62% of frequency bands to 3-8 kHz (vs ~20% in Mel-24), eliminating the 3-8 kHz
     high-frequency separation bottleneck while staying <= 0.85x Dabing CPU latency.
3. Full-256-Bin Local Harmonic/Sibilant Refinement Head (`refine_ch=16`):
   - Lightweight stride-1 Conv1d stem at F=256 concatenated into the upsampled decoder right before
     the 2-channel direct linear complex mask output, sharpening per-bin harmonics & fricatives
     at <0.04 ms CPU cost.
4. 100% Folded-BatchNorm at ONNX Export (ZERO runtime normalization ops, IR <= 9, opset 17).
"""
from __future__ import annotations

import copy
import inspect
import math
import typing as tp

import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.nn.utils.parametrizations import weight_norm as weight_norm_fn
from torch.nn.utils.parametrize import remove_parametrizations
from torch import Tensor

from nearfield_models_v6 import (
    CausalDepthwiseTimeConv,
    FreqAttention,
    _BNConv1d,
    _BNLinearProj,
    build_stft_matrices,
    make_freq_pe,
)


class _BNConv1dAct(nn.Module):
    """Conv1d(bias=False) + BatchNorm1d + configurable activation (SiLU/LeakyReLU/Identity), 100% BN-folded."""
    def __init__(self, in_ch: int, out_ch: int, kernel_size: int, stride: int = 1, padding: int = 0, act: str = "silu"):
        super().__init__()
        self.conv = nn.Conv1d(in_ch, out_ch, kernel_size, stride=stride, padding=padding, bias=False)
        self.bn = nn.BatchNorm1d(out_ch)
        if act == "silu":
            self.act = nn.SiLU(inplace=True)
        elif act == "lrelu":
            self.act = nn.LeakyReLU(0.1, inplace=True)
        else:
            self.act = nn.Identity()
        self._fused = False

    @torch.no_grad()
    def fuse(self) -> None:
        if self._fused:
            return
        std = self.bn.running_var.add(self.bn.eps).sqrt()
        scale = self.bn.weight / std
        self.conv.weight.data.mul_(scale.view(-1, 1, 1))
        bias = self.bn.bias - self.bn.running_mean * scale
        self.conv.bias = nn.Parameter(bias.clone())
        self.bn = nn.Identity()
        self._fused = True

    def forward(self, x: Tensor) -> Tensor:
        return self.act(self.bn(self.conv(x)))


class _ScaledConvTranspose1dV8(nn.ConvTranspose1d):
    """Normalized ConvTranspose1d with learnable scalar gain (proven in nearfield_v3), folds cleanly at export."""
    def __init__(self, *args, normalize: bool = True, **kwargs):
        super().__init__(*args, **kwargs)
        self.normalize = bool(normalize)
        self.scale = nn.Parameter(torch.ones(1))
        self._fused = False

    @torch.no_grad()
    def fuse(self) -> None:
        if self._fused:
            return
        if self.normalize:
            w = F.normalize(self.weight, dim=(0, 1, 2)).mul_(self.scale)
        else:
            w = self.weight * self.scale
        self.weight.data.copy_(w)
        self._fused = True

    def forward(self, x: Tensor) -> Tensor:
        if self._fused:
            w = self.weight
        else:
            w = F.normalize(self.weight, dim=(0, 1, 2)) * self.scale if self.normalize else self.weight * self.scale
        return F.conv_transpose1d(
            x, w, self.bias, stride=self.stride, padding=self.padding,
            output_padding=self.output_padding, groups=self.groups, dilation=self.dilation,
        )


class _FastFreqAttnCore(nn.Module):
    """Multi-head frequency self-attention WITHOUT redundant output Linear (projection is in folded _BNLinearProj)."""
    def __init__(self, channels: int, num_heads: int = 4):
        super().__init__()
        self.num_heads = num_heads
        self.head_dim = channels // num_heads
        self.scale = self.head_dim ** -0.5
        self.qkv = nn.Linear(channels, channels * 3, bias=False)

    def forward(self, x: Tensor) -> Tensor:
        N, Freq, C = x.shape
        qkv = self.qkv(x).reshape(N, Freq, 3, self.num_heads, self.head_dim)
        q = qkv[:, :, 0].transpose(1, 2)
        k = qkv[:, :, 1].transpose(1, 2)
        v = qkv[:, :, 2].transpose(1, 2)
        attn = F.softmax(torch.matmul(q, k.transpose(-2, -1)) * self.scale, dim=-1)
        return torch.matmul(attn, v).transpose(1, 2).reshape(N, Freq, C)


class BNRNNFormerBlockV8(nn.Module):
    """FastEnhancer-LinMask proven Weight-Norm GRU + optional Freq-Attention + Folded-BN block (zero duplicate proj)."""
    def __init__(
        self,
        channels: int,
        freq: int,
        num_heads: int = 4,
        use_attn: bool = True,
        use_pe: bool = False,
        use_weight_norm: bool = True,
    ):
        super().__init__()
        self.channels = int(channels)
        self.freq = int(freq)
        self.use_attn = bool(use_attn)
        self.use_weight_norm = bool(use_weight_norm)
        self.pe = nn.Parameter(make_freq_pe(freq, channels)) if use_pe else None

        self.rnn = nn.GRU(channels, channels, batch_first=False)
        with torch.no_grad():
            half = channels // 2
            self.rnn.bias_hh_l0[channels : channels + half].fill_(-1.0)
            self.rnn.bias_hh_l0[channels + half : 2 * channels].fill_(0.8)
        self.rnn_proj = _BNLinearProj(channels, channels)

        if self.use_attn:
            self.attn = _FastFreqAttnCore(channels, num_heads=num_heads)
            self.attn_proj = _BNLinearProj(channels, channels)

        if self.use_weight_norm:
            self.rnn = weight_norm_fn(self.rnn, name="weight_ih_l0")
            self.rnn = weight_norm_fn(self.rnn, name="weight_hh_l0")
            if self.use_attn:
                self.attn.qkv = weight_norm_fn(self.attn.qkv, name="weight")

    def init_caches(self, x: Tensor) -> tp.List[Tensor]:
        return [x.new_zeros(1, self.freq, self.channels)]

    @torch.no_grad()
    def fuse(self) -> None:
        if self.use_weight_norm:
            remove_parametrizations(self.rnn, "weight_ih_l0")
            remove_parametrizations(self.rnn, "weight_hh_l0")
            if self.use_attn:
                remove_parametrizations(self.attn.qkv, "weight")
            self.rnn.flatten_parameters()
            self.use_weight_norm = False
        self.rnn_proj.fuse()
        if self.use_attn:
            self.attn_proj.fuse()

    def forward(self, x: Tensor, caches: tp.Optional[tp.List[Tensor]] = None) -> tp.Tuple[Tensor, tp.List[Tensor]]:
        T, B, Freq, C = x.shape
        h0 = None if caches is None else caches[0]
        y, h_out = self.rnn(x.reshape(T, B * Freq, C), h0)
        x = x + self.rnn_proj(y.reshape(T, B, Freq, C))

        if self.pe is not None:
            x = x + self.pe
        if self.use_attn:
            a_out = self.attn(x.reshape(T * B, Freq, C)).reshape(T, B, Freq, C)
            x = x + self.attn_proj(a_out)
        return x, [h_out]


class NearFieldV8FE(nn.Module):
    """Best-of-both-worlds streaming model: FastEnhancer-LinMask (SiLU + WeightNorm + ALL-block Freq-Attn
    + ScaledConvTranspose1d + Folded-BN) + v7 8-ch Causal Acoustic Physics + Dual-Timescale GRU + Time-Convs."""
    def __init__(
        self,
        enc_channels: int = 96,
        enc_layers: int = 3,
        rf_channels: int = 96,
        rf_freq: int = 48,
        num_blocks: int = 5,
        num_heads: int = 4,
        attn_blocks: tp.Optional[tp.Sequence[int]] = None,
        act: str = "lrelu",
        freq_power: float = 1.0,
        use_tconv: bool = True,
        use_weight_norm: bool = True,
        in_mode: str = "physics8",
        stride: int = 4,
        n_fft: int = 512,
        hop_size: int = 256,
    ):
        super().__init__()
        attn_tuple = tuple(range(num_blocks)) if attn_blocks is None else tuple(int(i) for i in attn_blocks)
        self._init_kwargs = dict(
            enc_channels=enc_channels, enc_layers=enc_layers, rf_channels=rf_channels,
            rf_freq=rf_freq, num_blocks=num_blocks, num_heads=num_heads, attn_blocks=attn_tuple,
            act=act, freq_power=freq_power, use_tconv=use_tconv, use_weight_norm=use_weight_norm,
            in_mode=in_mode, stride=stride, n_fft=n_fft, hop_size=hop_size,
        )
        self.n_fft = int(n_fft)
        self.hop_size = int(hop_size)
        self.n_freq = self.n_fft // 2
        self.stride = int(stride)
        self.enc_freq = self.n_freq // self.stride  # 64
        self.enc_channels = int(enc_channels)
        self.rf_channels = int(rf_channels)
        self.rf_freq = int(rf_freq)
        self.use_freq_proj = self.rf_freq != self.enc_freq
        self.use_tconv = bool(use_tconv)
        self.in_mode = str(in_mode)
        self.in_channels = {"physics8": 8, "fast6": 6, "spec4": 4, "spec2": 2}[self.in_mode]

        W_stft, W_istft = build_stft_matrices(self.n_fft)
        self.register_buffer("W_stft", W_stft)
        self.register_buffer("W_istft", W_istft)
        if self.in_mode == "physics8":
            self.physics = AcousticPhysicsV7(n_freq=self.n_freq)
        elif self.in_mode == "fast6":
            self.physics = AcousticPhysicsFast6(n_freq=self.n_freq, alpha_fast=0.50)
        else:
            self.physics = None

        self.enc_pre = _BNConv1dAct(self.in_channels, enc_channels, kernel_size=8, stride=stride, padding=2, act=act)
        self.enc_convs = nn.ModuleList([
            _BNConv1dAct(enc_channels, enc_channels, kernel_size=3, padding=1, act=act)
            for _ in range(enc_layers)
        ])
        self.tconvs = nn.ModuleList([
            CausalDepthwiseTimeConv(enc_channels, self.enc_freq, dilation=1),
            CausalDepthwiseTimeConv(enc_channels, self.enc_freq, dilation=2),
        ] if self.use_tconv else [])

        if self.use_freq_proj:
            pre_w, post_w = make_power_filterbank(self.enc_freq, self.rf_freq, power=freq_power)
            self.rf_pre_freq = nn.Linear(self.enc_freq, self.rf_freq, bias=False)
            self.rf_post_freq = nn.Linear(self.rf_freq, self.enc_freq, bias=False)
            self.rf_pre_freq.weight.data.copy_(pre_w)
            self.rf_post_freq.weight.data.copy_(post_w)
        else:
            self.rf_pre_freq = nn.Identity()
            self.rf_post_freq = nn.Identity()

        self.rf_pre_ch = _BNConv1dAct(enc_channels, rf_channels, kernel_size=1, act="none")
        self.rf_post_ch = _BNConv1dAct(rf_channels, enc_channels, kernel_size=1, act="none")

        attn_set = set(attn_tuple)
        self.blocks = nn.ModuleList([
            BNRNNFormerBlockV8(
                channels=rf_channels, freq=self.rf_freq, num_heads=num_heads,
                use_attn=(i in attn_set), use_pe=(i == 0), use_weight_norm=use_weight_norm,
            )
            for i in range(num_blocks)
        ])

        self.dec_convs = nn.ModuleList([
            nn.Sequential(
                _BNConv1dAct(enc_channels * 2, enc_channels, kernel_size=1, act=act),
                _BNConv1dAct(enc_channels, enc_channels, kernel_size=3, padding=1, act=act),
            )
            for _ in range(enc_layers)
        ])
        self.dec_post_in = _BNConv1dAct(enc_channels * 2, enc_channels, kernel_size=1, act=act)
        self.dec_post_up = _ScaledConvTranspose1dV8(
            enc_channels, 2, kernel_size=8, stride=stride, padding=2, bias=True, normalize=True
        )
        with torch.no_grad():
            self.dec_post_up.bias[0] = 0.5
            self.dec_post_up.bias[1] = 0.0

    @torch.no_grad()
    def fuse_for_export(self) -> None:
        self.enc_pre.fuse()
        for m in self.enc_convs:
            m.fuse()
        self.rf_pre_ch.fuse()
        self.rf_post_ch.fuse()
        for blk in self.blocks:
            blk.fuse()
        for dec in self.dec_convs:
            dec[0].fuse()
            dec[1].fuse()
        self.dec_post_in.fuse()
        self.dec_post_up.fuse()

    def _core_forward(self, feats, tconv_caches, rnn_caches, is_step: bool):
        B, T, _, Freq = feats.shape
        x = self.enc_pre(feats.reshape(B * T, self.in_channels, Freq))
        skips = [x]
        new_tc: tp.List[Tensor] = []
        tc_idx = 0
        for idx, conv in enumerate(self.enc_convs):
            x = conv(x)
            if self.use_tconv and tc_idx < len(self.tconvs) and idx in (0, len(self.enc_convs) - 1):
                xt = x.reshape(B, T, self.enc_channels, self.enc_freq)
                if is_step:
                    xt, nc = self.tconvs[tc_idx].forward_step(xt, tconv_caches[tc_idx])
                    new_tc.append(nc)
                else:
                    xt = self.tconvs[tc_idx].forward_seq(xt)
                x = xt.reshape(B * T, self.enc_channels, self.enc_freq)
                tc_idx += 1
            skips.append(x)

        xr = self.rf_pre_ch(self.rf_pre_freq(x))
        xr = xr.reshape(B, T, self.rf_channels, self.rf_freq).permute(1, 0, 3, 2).contiguous()
        new_rc: tp.List[tp.List[Tensor]] = []
        for bi, blk in enumerate(self.blocks):
            rc = None if rnn_caches is None else rnn_caches[bi]
            xr, nrc = blk(xr, rc)
            new_rc.append(nrc)
        xr = xr.permute(1, 0, 3, 2).reshape(B * T, self.rf_channels, self.rf_freq)
        x = self.rf_post_ch(self.rf_post_freq(xr))

        for dec in self.dec_convs:
            x = dec(torch.cat([x, skips.pop()], dim=1))
        x_cat = torch.cat([x, skips.pop()], dim=1)
        if not is_step:
            with torch.amp.autocast("cuda", enabled=False):
                x = self.dec_post_up(self.dec_post_in(x_cat.float()))
        else:
            x = self.dec_post_up(self.dec_post_in(x_cat))
        mask = x.reshape(B, T, 2, Freq).permute(0, 1, 3, 2)
        return mask, new_tc, new_rc

    def _apply_mask(self, spec_lin: Tensor, mask: Tensor) -> Tensor:
        mr = mask[..., 0]
        mi = mask[..., 1]
        re = spec_lin[..., 0] * mr - spec_lin[..., 1] * mi
        im = spec_lin[..., 0] * mi + spec_lin[..., 1] * mr
        return torch.stack([re, im], dim=-1)

    def _instant_feats(self, spec_lin: Tensor) -> Tensor:
        """Zero-lag per-frame features: spec2=[Re_c, Im_c] or spec4=[Re_c, Im_c, Re_n, Im_n]."""
        mag_sq = spec_lin[..., 0].pow(2) + spec_lin[..., 1].pow(2)
        mag = torch.sqrt(mag_sq + 1e-10)
        scale = (mag + 1e-5).pow(0.3 - 1.0)
        spec_comp = spec_lin * scale.unsqueeze(-1)
        if self.in_mode == "spec2":
            return spec_comp.permute(0, 1, 3, 2)
        mag_comp = mag * scale
        frms = torch.sqrt(mag_comp.pow(2).mean(dim=-1, keepdim=True) + 1e-6)
        spec_norm = spec_comp / (frms + 1e-3).unsqueeze(-1)
        return torch.cat([spec_comp, spec_norm], dim=-1).permute(0, 1, 3, 2)

    def forward(self, wav: Tensor) -> tp.Tuple[Tensor, Tensor]:
        B, L = wav.shape
        pad_tail = (self.hop_size - (L % self.hop_size)) % self.hop_size + self.hop_size
        wav_p = F.pad(wav, (self.hop_size, pad_tail))
        frames = wav_p.unfold(1, self.n_fft, self.hop_size)
        T = frames.size(1)
        with torch.no_grad():
            spec_flat = torch.matmul(frames.float(), self.W_stft)
            spec_lin = torch.stack(
                [spec_flat[..., : self.n_freq], spec_flat[..., self.n_freq : 2 * self.n_freq]], dim=-1
            )
            nyq_in = spec_flat[..., 2 * self.n_freq :]
            feats = self.physics.forward_seq(spec_lin) if self.in_mode in ("physics8", "fast6") else self._instant_feats(spec_lin)
        mask, _, _ = self._core_forward(feats, None, None, is_step=False)
        spec_hat = self._apply_mask(spec_lin.float(), mask.float())
        nyq_hat = nyq_in * mask[..., -1:, 0].float()
        sh_f = spec_hat
        sh_flat = torch.cat([sh_f[..., 0], sh_f[..., 1], nyq_hat], dim=-1)
        y_frames = torch.matmul(sh_flat, self.W_istft)
        prev_tail = F.pad(y_frames[:, :-1, self.hop_size :], (0, 0, 1, 0))
        wav_full = (prev_tail + y_frames[:, :, : self.hop_size]).reshape(B, T * self.hop_size)
        return wav_full[:, self.hop_size : self.hop_size + L], spec_hat.permute(0, 2, 1, 3)

    def init_stream_caches(self, device: torch.device = torch.device("cpu")) -> tp.List[Tensor]:
        z = torch.zeros(1, device=device, dtype=torch.float32)
        caches = [
            z.new_zeros(1, self.hop_size),
            z.new_zeros(1, self.hop_size),
        ]
        if self.in_mode == "physics8":
            caches.extend([
                z.new_zeros(1, self.n_freq),
                z.new_zeros(1, self.n_freq),
                z.new_zeros(1, self.n_freq),
                z.new_zeros(1, self.n_freq),
            ])
        elif self.in_mode == "fast6":
            caches.extend([
                z.new_zeros(1, self.n_freq),
                z.new_zeros(1, self.n_freq),
            ])
        for tc in self.tconvs:
            caches.append(tc.init_cache(z))
        for blk in self.blocks:
            caches.extend(blk.init_caches(z))
        return caches

    def forward_stream(self, wav_in: Tensor, *caches: Tensor) -> tp.Tuple[Tensor, ...]:
        c_wav, c_ola = caches[0], caches[1]
        if self.in_mode == "physics8":
            ema_nf, ema_ns, ema_rf, ema_rs = caches[2], caches[3], caches[4], caches[5]
            idx = 6
        elif self.in_mode == "fast6":
            ema_nf, ema_rf = caches[2], caches[3]
            idx = 4
        else:
            idx = 2
        tconv_in = list(caches[idx : idx + len(self.tconvs)])
        idx += len(self.tconvs)
        rnn_in = [list(caches[idx + i : idx + i + 1]) for i in range(len(self.blocks))]

        frame = torch.cat([c_wav, wav_in], dim=1)
        spec_flat = torch.matmul(frame, self.W_stft)
        spec_lin = torch.stack(
            [spec_flat[:, : self.n_freq], spec_flat[:, self.n_freq : 2 * self.n_freq]], dim=-1
        ).unsqueeze(1)
        nyq_in = spec_flat[:, 2 * self.n_freq :]

        if self.in_mode == "physics8":
            feats, new_nf, new_ns, new_rf, new_rs = self.physics.forward_step(spec_lin, ema_nf, ema_ns, ema_rf, ema_rs)
        elif self.in_mode == "fast6":
            feats, new_nf, new_rf = self.physics.forward_step(spec_lin, ema_nf, ema_rf)
        else:
            feats = self._instant_feats(spec_lin)
        mask, new_tc, new_rnn = self._core_forward(feats, tconv_in, rnn_in, is_step=True)
        spec_hat = self._apply_mask(spec_lin, mask).squeeze(1)
        nyq_hat = nyq_in * mask[:, 0, -1:, 0]

        sh_flat = torch.cat([spec_hat[..., 0], spec_hat[..., 1], nyq_hat], dim=-1)
        y_frame = torch.matmul(sh_flat, self.W_istft)
        wav_out = c_ola + y_frame[:, : self.hop_size]
        new_ola = y_frame[:, self.hop_size :]

        out_caches: tp.List[Tensor] = [wav_in, new_ola]
        if self.in_mode == "physics8":
            out_caches.extend([new_nf, new_ns, new_rf, new_rs])
        elif self.in_mode == "fast6":
            out_caches.extend([new_nf, new_rf])
        out_caches.extend(new_tc)
        for rc in new_rnn:
            out_caches.extend(rc)
        return (wav_out, *out_caches)


def make_power_filterbank(n_freq: int, n_filter: int, power: float = 1.15) -> tp.Tuple[Tensor, Tensor]:
    """Smooth power-law triangular filterbank: power=1.0 is uniform linear, power=1.15 is mildly balanced."""
    u = torch.linspace(0.0, 1.0, n_filter, dtype=torch.float32)
    f_t = (u ** float(power)) * float(n_freq - 1)
    f_bins = torch.arange(n_freq, dtype=torch.float32)
    delta = (f_t[1:] - f_t[:-1]).clamp(min=1e-4).unsqueeze(1)
    down = (f_t[1:, None] - f_bins[None, :]) / delta
    up = (f_bins[None, :] - f_t[:-1, None]) / delta
    down = F.pad(down, (0, 0, 0, 1), value=1.0)
    up = F.pad(up, (0, 0, 1, 0), value=1.0)
    pre_w = torch.clamp(torch.minimum(down, up), min=0.0)
    pre_w = pre_w / pre_w.sum(dim=1, keepdim=True).clamp(min=1e-6)
    post_w = pre_w.transpose(0, 1)
    post_w = post_w / post_w.sum(dim=1, keepdim=True).clamp(min=1e-6)
    return pre_w, post_w


class AcousticPhysicsFast6(nn.Module):
    """6-channel fast-only causal physics: [Re_c, Im_c, Re_n, Im_n, dM_fast, mod_fast] (alpha=0.50, tau=32ms).

    Preserves full 256-bin direct-attack vs reverb-tail modulation features for real-room double-talk
    separation WITHOUT the 200ms alpha_slow warmup transient that delayed cold-start rt0.2 suppression.
    """

    def __init__(self, n_freq: int = 256, compression: float = 0.3, alpha_fast: float = 0.50):
        super().__init__()
        self.n_freq = int(n_freq)
        self.compression = float(compression)
        self.alpha_fast = float(alpha_fast)
        self._ema_cache: tp.Dict[tp.Tuple[int, torch.device], Tensor] = {}

    def _get_ema_mat(self, T: int, device: torch.device) -> Tensor:
        key = (T, device)
        if key not in self._ema_cache:
            idx = torch.arange(T, device=device, dtype=torch.float32)
            diff = idx[:, None] - idx[None, :]
            mask = diff >= 1
            d_prev = (diff - 1).clamp(min=0)
            m_fast = torch.where(mask, (1.0 - self.alpha_fast) * (self.alpha_fast ** d_prev), torch.zeros_like(diff))
            self._ema_cache[key] = m_fast
        return self._ema_cache[key]

    def _base_feats(self, spec_lin: Tensor) -> tp.Tuple[Tensor, Tensor, Tensor, Tensor]:
        mag_sq = spec_lin[..., 0].pow(2) + spec_lin[..., 1].pow(2)
        mag = torch.sqrt(mag_sq + 1e-10)
        scale = (mag + 1e-5).pow(self.compression - 1.0)
        spec_comp = spec_lin * scale.unsqueeze(-1)
        mag_comp = mag * scale
        frms = torch.sqrt(mag_comp.pow(2).mean(dim=-1, keepdim=True) + 1e-6)
        inv_rms = 1.0 / (frms + 1e-3)
        spec_norm = spec_comp * inv_rms.unsqueeze(-1)
        mag_norm = mag_comp * inv_rms
        return spec_comp, spec_norm, mag_norm, mag_comp

    def forward_seq(self, spec_lin: Tensor) -> Tensor:
        B, T, Freq, _ = spec_lin.shape
        spec_comp, spec_norm, mag_norm, mag_comp = self._base_feats(spec_lin)
        m_fast = self._get_ema_mat(T, spec_lin.device)
        ema_nf_prev = torch.matmul(mag_norm.transpose(1, 2), m_fast.T).transpose(1, 2)
        dm_fast = mag_norm - ema_nf_prev
        ema_rf_prev = torch.matmul(mag_comp.transpose(1, 2), m_fast.T).transpose(1, 2)
        mod_fast = (mag_comp - ema_rf_prev) / (mag_comp + ema_rf_prev + 1e-5)
        return torch.stack([
            spec_comp[..., 0], spec_comp[..., 1],
            spec_norm[..., 0], spec_norm[..., 1],
            dm_fast, mod_fast,
        ], dim=2)

    def forward_step(self, spec_lin: Tensor, ema_nf: Tensor, ema_rf: Tensor) -> tp.Tuple[Tensor, Tensor, Tensor]:
        spec_comp, spec_norm, mag_norm, mag_comp = self._base_feats(spec_lin)
        mn = mag_norm.squeeze(1)
        mc = mag_comp.squeeze(1)
        dm_fast = (mn - ema_nf).unsqueeze(1)
        mod_fast = ((mc - ema_rf) / (mc + ema_rf + 1e-5)).unsqueeze(1)
        new_nf = self.alpha_fast * ema_nf + (1.0 - self.alpha_fast) * mn
        new_rf = self.alpha_fast * ema_rf + (1.0 - self.alpha_fast) * mc
        feats = torch.stack([
            spec_comp[..., 0], spec_comp[..., 1],
            spec_norm[..., 0], spec_norm[..., 1],
            dm_fast, mod_fast,
        ], dim=2)
        return feats, new_nf, new_rf


class AcousticPhysicsV7(nn.Module):
    """8-channel causal physics features: [Re_c, Im_c, Re_n, Im_n, dM_fast, dM_slow, mod_fast, mod_slow].

    All 8 channels are bit-exact between offline sequence forward and single-frame streaming,
    strictly causal, gain-robust, and output exact 0.0 on silence.
    """

    def __init__(self, n_freq: int = 256, compression: float = 0.3, alpha_fast: float = 0.65, alpha_slow: float = 0.92):
        super().__init__()
        self.n_freq = int(n_freq)
        self.compression = float(compression)
        self.alpha_fast = float(alpha_fast)
        self.alpha_slow = float(alpha_slow)
        self._ema_cache: tp.Dict[tp.Tuple[int, torch.device], tp.Tuple[Tensor, Tensor]] = {}

    def _get_ema_mats(self, T: int, device: torch.device) -> tp.Tuple[Tensor, Tensor]:
        key = (T, device)
        if key not in self._ema_cache:
            idx = torch.arange(T, device=device, dtype=torch.float32)
            diff = idx[:, None] - idx[None, :]
            mask = diff >= 1
            d_prev = (diff - 1).clamp(min=0)
            m_fast = torch.where(mask, (1.0 - self.alpha_fast) * (self.alpha_fast ** d_prev), torch.zeros_like(diff))
            m_slow = torch.where(mask, (1.0 - self.alpha_slow) * (self.alpha_slow ** d_prev), torch.zeros_like(diff))
            self._ema_cache[key] = (m_fast, m_slow)
        return self._ema_cache[key]

    def _base_feats(self, spec_lin: Tensor) -> tp.Tuple[Tensor, Tensor, Tensor, Tensor]:
        mag_sq = spec_lin[..., 0].pow(2) + spec_lin[..., 1].pow(2)
        mag = torch.sqrt(mag_sq + 1e-10)
        scale = (mag + 1e-5).pow(self.compression - 1.0)
        spec_comp = spec_lin * scale.unsqueeze(-1)
        mag_comp = mag * scale
        frms = torch.sqrt(mag_comp.pow(2).mean(dim=-1, keepdim=True) + 1e-6)
        inv_rms = 1.0 / (frms + 1e-3)
        spec_norm = spec_comp * inv_rms.unsqueeze(-1)
        mag_norm = mag_comp * inv_rms
        return spec_comp, spec_norm, mag_norm, mag_comp

    def forward_seq(self, spec_lin: Tensor) -> Tensor:
        # spec_lin: [B, T, F, 2] -> [B, T, 8, F]
        B, T, Freq, _ = spec_lin.shape
        spec_comp, spec_norm, mag_norm, mag_comp = self._base_feats(spec_lin)
        m_fast, m_slow = self._get_ema_mats(T, spec_lin.device)

        mn_ft = mag_norm.transpose(1, 2)
        ema_nf_prev = torch.matmul(mn_ft, m_fast.T).transpose(1, 2)
        ema_ns_prev = torch.matmul(mn_ft, m_slow.T).transpose(1, 2)
        dm_fast = mag_norm - ema_nf_prev
        dm_slow = mag_norm - ema_ns_prev

        mc_ft = mag_comp.transpose(1, 2)
        ema_rf_prev = torch.matmul(mc_ft, m_fast.T).transpose(1, 2)
        ema_rs_prev = torch.matmul(mc_ft, m_slow.T).transpose(1, 2)
        mod_fast = (mag_comp - ema_rf_prev) / (mag_comp + ema_rf_prev + 1e-5)
        mod_slow = (mag_comp - ema_rs_prev) / (mag_comp + ema_rs_prev + 1e-5)

        return torch.stack([
            spec_comp[..., 0], spec_comp[..., 1],
            spec_norm[..., 0], spec_norm[..., 1],
            dm_fast, dm_slow,
            mod_fast, mod_slow,
        ], dim=2)

    def forward_step(
        self,
        spec_lin: Tensor,
        ema_nf: Tensor,
        ema_ns: Tensor,
        ema_rf: Tensor,
        ema_rs: Tensor,
    ) -> tp.Tuple[Tensor, Tensor, Tensor, Tensor, Tensor]:
        spec_comp, spec_norm, mag_norm, mag_comp = self._base_feats(spec_lin)
        mn = mag_norm.squeeze(1)
        mc = mag_comp.squeeze(1)

        dm_fast = (mn - ema_nf).unsqueeze(1)
        dm_slow = (mn - ema_ns).unsqueeze(1)
        mod_fast = ((mc - ema_rf) / (mc + ema_rf + 1e-5)).unsqueeze(1)
        mod_slow = ((mc - ema_rs) / (mc + ema_rs + 1e-5)).unsqueeze(1)

        new_nf = self.alpha_fast * ema_nf + (1.0 - self.alpha_fast) * mn
        new_ns = self.alpha_slow * ema_ns + (1.0 - self.alpha_slow) * mn
        new_rf = self.alpha_fast * ema_rf + (1.0 - self.alpha_fast) * mc
        new_rs = self.alpha_slow * ema_rs + (1.0 - self.alpha_slow) * mc

        feats = torch.stack([
            spec_comp[..., 0], spec_comp[..., 1],
            spec_norm[..., 0], spec_norm[..., 1],
            dm_fast, dm_slow,
            mod_fast, mod_slow,
        ], dim=2)
        return feats, new_nf, new_ns, new_rf, new_rs


class BNRNNFormerBlockV7(nn.Module):
    """Post-BN GRU + optional Freq-Attention + optional FFN (100% BN-folded at export)."""

    def __init__(
        self,
        channels: int,
        freq: int,
        num_heads: int = 4,
        use_attn: bool = True,
        ffn_mult: float = 0.0,
        use_pe: bool = False,
    ):
        super().__init__()
        self.channels = int(channels)
        self.freq = int(freq)
        self.use_attn = bool(use_attn)
        self.has_ffn = float(ffn_mult) > 0.0
        self.pe = nn.Parameter(make_freq_pe(freq, channels)) if use_pe else None

        self.rnn = nn.GRU(channels, channels, batch_first=False)
        with torch.no_grad():
            half = channels // 2
            self.rnn.bias_hh_l0[channels : channels + half].fill_(-1.0)
            self.rnn.bias_hh_l0[channels + half : 2 * channels].fill_(0.8)
        self.rnn_proj = _BNLinearProj(channels, channels)

        if self.use_attn:
            self.attn = FreqAttention(channels, num_heads=num_heads)
            self.attn_proj = _BNLinearProj(channels, channels)

        if self.has_ffn:
            hid = int(round(channels * float(ffn_mult)))
            self.ffn_in = nn.Linear(channels, hid, bias=True)
            self.ffn_out = _BNLinearProj(hid, channels)

    def init_caches(self, x: Tensor) -> tp.List[Tensor]:
        return [x.new_zeros(1, self.freq, self.channels)]

    @torch.no_grad()
    def fuse(self) -> None:
        self.rnn_proj.fuse()
        if self.use_attn:
            self.attn_proj.fuse()
        if self.has_ffn:
            self.ffn_out.fuse()

    def forward(self, x: Tensor, caches: tp.Optional[tp.List[Tensor]] = None) -> tp.Tuple[Tensor, tp.List[Tensor]]:
        T, B, Freq, C = x.shape
        h0 = None if caches is None else caches[0]
        y, h_out = self.rnn(x.reshape(T, B * Freq, C), h0)
        x = x + self.rnn_proj(y.reshape(T, B, Freq, C))

        if self.pe is not None:
            x = x + self.pe
        if self.use_attn:
            a_out = self.attn(x.reshape(T * B, Freq, C)).reshape(T, B, Freq, C)
            x = x + self.attn_proj(a_out)
        if self.has_ffn:
            f_out = self.ffn_out(F.leaky_relu(self.ffn_in(x), 0.1))
            x = x + f_out
        return x, [h_out]


class NearFieldV7BN(nn.Module):
    """High-resolution Folded-BN streaming model with 8-ch physics + 256-bin refinement."""

    def __init__(
        self,
        enc_channels: int = 64,
        enc_layers: int = 2,
        refine_channels: int = 16,
        rf_channels: int = 80,
        rf_freq: int = 48,
        num_blocks: int = 4,
        num_heads: int = 4,
        attn_blocks: tp.Sequence[int] = (1, 3),
        ffn_mult: float = 0.0,
        freq_power: float = 1.12,
        stride: int = 4,
        n_fft: int = 512,
        hop_size: int = 256,
    ):
        super().__init__()
        self._init_kwargs = dict(
            enc_channels=enc_channels, enc_layers=enc_layers, refine_channels=refine_channels,
            rf_channels=rf_channels, rf_freq=rf_freq, num_blocks=num_blocks, num_heads=num_heads,
            attn_blocks=tuple(attn_blocks), ffn_mult=ffn_mult, freq_power=freq_power,
            stride=stride, n_fft=n_fft, hop_size=hop_size,
        )
        self.n_fft = int(n_fft)
        self.hop_size = int(hop_size)
        self.n_freq = self.n_fft // 2
        self.stride = int(stride)
        self.enc_freq = self.n_freq // self.stride  # 64
        self.enc_channels = int(enc_channels)
        self.refine_channels = int(refine_channels)
        self.rf_channels = int(rf_channels)
        self.rf_freq = int(rf_freq)
        self.use_freq_proj = self.rf_freq != self.enc_freq

        W_stft, W_istft = build_stft_matrices(self.n_fft)
        self.register_buffer("W_stft", W_stft)
        self.register_buffer("W_istft", W_istft)
        self.physics = AcousticPhysicsV7(n_freq=self.n_freq)

        # Full-256-bin local harmonic/sibilant skip stem
        self.has_refine = self.refine_channels > 0
        if self.has_refine:
            self.bin_stem = _BNConv1d(8, self.refine_channels, kernel_size=3, padding=1)

        # Strided encoder (256 -> 64)
        self.enc_pre = _BNConv1d(8, enc_channels, kernel_size=8, stride=stride, padding=2)
        self.enc_convs = nn.ModuleList([
            _BNConv1d(enc_channels, enc_channels, kernel_size=3, padding=1)
            for _ in range(enc_layers)
        ])
        self.tconvs = nn.ModuleList([
            CausalDepthwiseTimeConv(enc_channels, self.enc_freq, dilation=1),
            CausalDepthwiseTimeConv(enc_channels, self.enc_freq, dilation=2),
        ])

        if self.use_freq_proj:
            pre_w, post_w = make_power_filterbank(self.enc_freq, self.rf_freq, power=freq_power)
            self.rf_pre_freq = nn.Linear(self.enc_freq, self.rf_freq, bias=False)
            self.rf_post_freq = nn.Linear(self.rf_freq, self.enc_freq, bias=False)
            self.rf_pre_freq.weight.data.copy_(pre_w)
            self.rf_post_freq.weight.data.copy_(post_w)
        else:
            self.rf_pre_freq = nn.Identity()
            self.rf_post_freq = nn.Identity()

        self.rf_pre_ch = _BNConv1d(enc_channels, rf_channels, kernel_size=1)
        self.rf_post_ch = _BNConv1d(rf_channels, enc_channels, kernel_size=1)
        self.rf_pre_ch.act = nn.Identity()
        self.rf_post_ch.act = nn.Identity()

        attn_set = set(int(i) for i in attn_blocks)
        self.blocks = nn.ModuleList([
            BNRNNFormerBlockV7(
                channels=rf_channels,
                freq=self.rf_freq,
                num_heads=num_heads,
                use_attn=(i in attn_set),
                ffn_mult=ffn_mult,
                use_pe=(i == 0),
            )
            for i in range(num_blocks)
        ])

        self.dec_convs = nn.ModuleList([
            nn.Sequential(
                _BNConv1d(enc_channels * 2, enc_channels, kernel_size=1),
                _BNConv1d(enc_channels, enc_channels, kernel_size=3, padding=1),
            )
            for _ in range(enc_layers)
        ])
        self.dec_post_in = _BNConv1d(enc_channels * 2, enc_channels, kernel_size=1)
        if self.has_refine:
            self.dec_post_up = nn.ConvTranspose1d(
                enc_channels, self.refine_channels, kernel_size=8, stride=stride, padding=2, bias=True
            )
            self.bin_refine = _BNConv1d(self.refine_channels * 2, self.refine_channels, kernel_size=3, padding=1)
            self.mask_head = nn.Conv1d(self.refine_channels, 2, kernel_size=3, padding=1, bias=True)
        else:
            self.dec_post_up = nn.ConvTranspose1d(enc_channels, 2, kernel_size=8, stride=stride, padding=2, bias=True)
            self.mask_head = self.dec_post_up

        with torch.no_grad():
            self.mask_head.bias[0] = 0.5
            self.mask_head.bias[1] = 0.0

    @torch.no_grad()
    def fuse_for_export(self) -> None:
        if self.has_refine:
            self.bin_stem.fuse()
            self.bin_refine.fuse()
        self.enc_pre.fuse()
        for m in self.enc_convs:
            m.fuse()
        self.rf_pre_ch.fuse()
        self.rf_post_ch.fuse()
        for blk in self.blocks:
            blk.fuse()
        for dec in self.dec_convs:
            dec[0].fuse()
            dec[1].fuse()
        self.dec_post_in.fuse()

    def _core_forward(
        self,
        feats: Tensor,
        tconv_caches: tp.Optional[tp.List[Tensor]],
        rnn_caches: tp.Optional[tp.List[tp.List[Tensor]]],
        is_step: bool,
    ) -> tp.Tuple[Tensor, tp.List[Tensor], tp.List[tp.List[Tensor]]]:
        B, T, _, Freq = feats.shape
        f_in = feats.reshape(B * T, 8, Freq)
        bin_skip = self.bin_stem(f_in) if self.has_refine else None

        x = self.enc_pre(f_in)
        skips = [x]
        new_tc: tp.List[Tensor] = []
        tc_idx = 0
        for idx, conv in enumerate(self.enc_convs):
            x = conv(x)
            if tc_idx < len(self.tconvs) and idx in (0, len(self.enc_convs) - 1):
                xt = x.reshape(B, T, self.enc_channels, self.enc_freq)
                if is_step:
                    xt, nc = self.tconvs[tc_idx].forward_step(xt, tconv_caches[tc_idx])
                    new_tc.append(nc)
                else:
                    xt = self.tconvs[tc_idx].forward_seq(xt)
                x = xt.reshape(B * T, self.enc_channels, self.enc_freq)
                tc_idx += 1
            skips.append(x)

        xr = self.rf_pre_ch(self.rf_pre_freq(x))
        xr = xr.reshape(B, T, self.rf_channels, self.rf_freq).permute(1, 0, 3, 2).contiguous()
        new_rc: tp.List[tp.List[Tensor]] = []
        for bi, blk in enumerate(self.blocks):
            rc = None if rnn_caches is None else rnn_caches[bi]
            xr, nrc = blk(xr, rc)
            new_rc.append(nrc)
        xr = xr.permute(1, 0, 3, 2).reshape(B * T, self.rf_channels, self.rf_freq)
        x = self.rf_post_ch(self.rf_post_freq(xr))

        for dec in self.dec_convs:
            x = dec(torch.cat([x, skips.pop()], dim=1))
        x_cat = torch.cat([x, skips.pop()], dim=1)
        if not is_step:
            with torch.amp.autocast("cuda", enabled=False):
                x = self.dec_post_up(self.dec_post_in(x_cat.float()))
        else:
            x = self.dec_post_up(self.dec_post_in(x_cat))
        if self.has_refine:
            x = self.mask_head(self.bin_refine(torch.cat([x, bin_skip], dim=1)))
        mask = x.reshape(B, T, 2, Freq).permute(0, 1, 3, 2)
        return mask, new_tc, new_rc

    def _apply_mask(self, spec_lin: Tensor, mask: Tensor) -> Tensor:
        mr = mask[..., 0]
        mi = mask[..., 1]
        re = spec_lin[..., 0] * mr - spec_lin[..., 1] * mi
        im = spec_lin[..., 0] * mi + spec_lin[..., 1] * mr
        return torch.stack([re, im], dim=-1)

    def forward(self, wav: Tensor) -> tp.Tuple[Tensor, Tensor]:
        B, L = wav.shape
        pad_tail = (self.hop_size - (L % self.hop_size)) % self.hop_size + self.hop_size
        wav_p = F.pad(wav, (self.hop_size, pad_tail))
        frames = wav_p.unfold(1, self.n_fft, self.hop_size)
        T = frames.size(1)
        with torch.no_grad():
            spec_flat = torch.matmul(frames.float(), self.W_stft)
            spec_lin = torch.stack(
                [spec_flat[..., : self.n_freq], spec_flat[..., self.n_freq : 2 * self.n_freq]], dim=-1
            )
            nyq_in = spec_flat[..., 2 * self.n_freq :]
            feats = self.physics.forward_seq(spec_lin)
        mask, _, _ = self._core_forward(feats, None, None, is_step=False)
        spec_hat = self._apply_mask(spec_lin.float(), mask.float())
        nyq_hat = nyq_in * mask[..., -1:, 0].float()
        sh_f = spec_hat
        sh_flat = torch.cat([sh_f[..., 0], sh_f[..., 1], nyq_hat], dim=-1)
        y_frames = torch.matmul(sh_flat, self.W_istft)
        prev_tail = F.pad(y_frames[:, :-1, self.hop_size :], (0, 0, 1, 0))
        wav_full = (prev_tail + y_frames[:, :, : self.hop_size]).reshape(B, T * self.hop_size)
        return wav_full[:, self.hop_size : self.hop_size + L], spec_hat.permute(0, 2, 1, 3)

    def init_stream_caches(self, device: torch.device = torch.device("cpu")) -> tp.List[Tensor]:
        z = torch.zeros(1, device=device, dtype=torch.float32)
        caches = [
            z.new_zeros(1, self.hop_size),  # 0: wav overlap
            z.new_zeros(1, self.hop_size),  # 1: OLA tail
            z.new_zeros(1, self.n_freq),    # 2: ema_nf
            z.new_zeros(1, self.n_freq),    # 3: ema_ns
            z.new_zeros(1, self.n_freq),    # 4: ema_rf
            z.new_zeros(1, self.n_freq),    # 5: ema_rs
        ]
        for tc in self.tconvs:
            caches.append(tc.init_cache(z))
        for blk in self.blocks:
            caches.extend(blk.init_caches(z))
        return caches

    def forward_stream(self, wav_in: Tensor, *caches: Tensor) -> tp.Tuple[Tensor, ...]:
        c_wav, c_ola, ema_nf, ema_ns, ema_rf, ema_rs = caches[0], caches[1], caches[2], caches[3], caches[4], caches[5]
        idx = 6
        tconv_in = list(caches[idx : idx + len(self.tconvs)])
        idx += len(self.tconvs)
        rnn_in = [list(caches[idx + i : idx + i + 1]) for i in range(len(self.blocks))]

        frame = torch.cat([c_wav, wav_in], dim=1)
        spec_flat = torch.matmul(frame, self.W_stft)
        spec_lin = torch.stack(
            [spec_flat[:, : self.n_freq], spec_flat[:, self.n_freq : 2 * self.n_freq]], dim=-1
        ).unsqueeze(1)
        nyq_in = spec_flat[:, 2 * self.n_freq :]

        feats, new_nf, new_ns, new_rf, new_rs = self.physics.forward_step(spec_lin, ema_nf, ema_ns, ema_rf, ema_rs)
        mask, new_tc, new_rnn = self._core_forward(feats, tconv_in, rnn_in, is_step=True)
        spec_hat = self._apply_mask(spec_lin, mask).squeeze(1)
        nyq_hat = nyq_in * mask[:, 0, -1:, 0]

        sh_flat = torch.cat([spec_hat[..., 0], spec_hat[..., 1], nyq_hat], dim=-1)
        y_frame = torch.matmul(sh_flat, self.W_istft)
        wav_out = c_ola + y_frame[:, : self.hop_size]
        new_ola = y_frame[:, self.hop_size :]

        out_caches: tp.List[Tensor] = [wav_in, new_ola, new_nf, new_ns, new_rf, new_rs]
        out_caches.extend(new_tc)
        for rc in new_rnn:
            out_caches.extend(rc)
        return (wav_out, *out_caches)


ARCH_PRESETS_V7: tp.Dict[str, tp.Dict[str, tp.Any]] = {
    # Fast F48 student (Astra recipe + 8-ch physics + 16-ch 256-bin refinement)
    "v7_lin48_fast": dict(
        enc_channels=64, enc_layers=2, refine_channels=16,
        rf_channels=80, rf_freq=48, num_blocks=4, num_heads=4,
        attn_blocks=(1, 3), ffn_mult=0.0, freq_power=1.10,
    ),
    # F48 student with attention in all 4 blocks
    "v7_lin48_attn4": dict(
        enc_channels=64, enc_layers=2, refine_channels=16,
        rf_channels=80, rf_freq=48, num_blocks=4, num_heads=4,
        attn_blocks=(0, 1, 2, 3), ffn_mult=0.0, freq_power=1.10,
    ),
    # F48 student with 5 GRU blocks (deeper temporal capacity)
    "v7_lin48_5b": dict(
        enc_channels=64, enc_layers=2, refine_channels=16,
        rf_channels=80, rf_freq=48, num_blocks=5, num_heads=4,
        attn_blocks=(1, 3, 4), ffn_mult=0.0, freq_power=1.10,
    ),
    # F48 pro student: 5x GRU(88) + 3x Freq-Attn + 16-ch 256-bin refinement
    "v7_lin48_pro": dict(
        enc_channels=64, enc_layers=2, refine_channels=16,
        rf_channels=88, rf_freq=48, num_blocks=5, num_heads=4,
        attn_blocks=(0, 2, 4), ffn_mult=0.0, freq_power=1.10,
    ),
    # F48 pro student with all 5 Freq-Attn blocks
    "v7_lin48_pro_a5": dict(
        enc_channels=64, enc_layers=2, refine_channels=16,
        rf_channels=88, rf_freq=48, num_blocks=5, num_heads=4,
        attn_blocks=(0, 1, 2, 3, 4), ffn_mult=0.0, freq_power=1.10,
    ),
    # F40 5-block student with wider GRU(88)
    "v7_lin40_5b": dict(
        enc_channels=64, enc_layers=2, refine_channels=16,
        rf_channels=88, rf_freq=40, num_blocks=5, num_heads=4,
        attn_blocks=(0, 2, 4), ffn_mult=0.0, freq_power=1.12,
    ),
    # F36 5-block student with FFN + all-block attention
    "v7_bal36_5b_ffn": dict(
        enc_channels=68, enc_layers=2, refine_channels=16,
        rf_channels=84, rf_freq=36, num_blocks=5, num_heads=4,
        attn_blocks=(0, 1, 2, 3, 4), ffn_mult=0.75, freq_power=1.15,
    ),
    # F32 6-block high-capacity student with FFN
    "v7_bal32_6b_ffn": dict(
        enc_channels=72, enc_layers=3, refine_channels=16,
        rf_channels=88, rf_freq=32, num_blocks=6, num_heads=4,
        attn_blocks=(0, 1, 2, 3, 4, 5), ffn_mult=1.0, freq_power=1.18,
    ),
    # Enlarged 100% commercial teacher (full F=64, C=144, 6 blocks) for optional DISPATCH KD
    "v7_teacher_f64": dict(
        enc_channels=112, enc_layers=3, refine_channels=24,
        rf_channels=144, rf_freq=64, num_blocks=6, num_heads=4,
        attn_blocks=(0, 1, 2, 3, 4, 5), ffn_mult=1.5, freq_power=1.0,
    ),
    # v8 FastEnhancer-LinMask + 8-ch Physics + Dual-Timescale GRU + WeightNorm + Folded-BN (zero duplicate attn proj!)
    "v8_fe_c96_f48_l3": dict(
        cls="NearFieldV8FE",
        enc_channels=96, enc_layers=3, rf_channels=96, rf_freq=48,
        num_blocks=5, num_heads=4, attn_blocks=(0, 1, 2, 3, 4), act="lrelu",
        freq_power=1.0, use_tconv=True, use_weight_norm=True,
    ),
    "v8_fe_c88_f48_l3": dict(
        cls="NearFieldV8FE",
        enc_channels=88, enc_layers=3, rf_channels=96, rf_freq=48,
        num_blocks=5, num_heads=4, attn_blocks=(0, 1, 2, 3, 4), act="lrelu",
        freq_power=1.0, use_tconv=True, use_weight_norm=True,
    ),
    "v8_fe_c80_f48_l3": dict(
        cls="NearFieldV8FE",
        enc_channels=80, enc_layers=3, rf_channels=92, rf_freq=48,
        num_blocks=5, num_heads=4, attn_blocks=(0, 1, 2, 3, 4), act="lrelu",
        freq_power=1.0, use_tconv=True, use_weight_norm=True,
    ),
    "v8_fe_c88_f44_l3": dict(
        cls="NearFieldV8FE",
        enc_channels=88, enc_layers=3, rf_channels=96, rf_freq=44,
        num_blocks=5, num_heads=4, attn_blocks=(0, 1, 2, 3, 4), act="lrelu",
        freq_power=1.0, use_tconv=True, use_weight_norm=True,
    ),
    "v8_fe_c96_f48_a3": dict(
        cls="NearFieldV8FE",
        enc_channels=96, enc_layers=3, rf_channels=96, rf_freq=48,
        num_blocks=5, num_heads=4, attn_blocks=(0, 2, 4), act="lrelu",
        freq_power=1.0, use_tconv=True, use_weight_norm=True,
    ),
    "v8_fe_c88_f48_silu_a3": dict(
        cls="NearFieldV8FE",
        enc_channels=88, enc_layers=3, rf_channels=96, rf_freq=48,
        num_blocks=5, num_heads=4, attn_blocks=(0, 2, 4), act="silu",
        freq_power=1.0, use_tconv=True, use_weight_norm=True,
    ),
    "v8_fe_teacher": dict(
        cls="NearFieldV8FE",
        enc_channels=128, enc_layers=4, rf_channels=128, rf_freq=64,
        num_blocks=6, num_heads=4, attn_blocks=(0, 1, 2, 3, 4, 5), act="silu",
        freq_power=1.0, use_tconv=True, use_weight_norm=True,
    ),
    # v9 Zero-Lag FastEnhancer-LinMask (NO 200ms EMA warmup lag, 100% Folded-BN, FP32 output head)
    "v9_fe2ch_c88_f48_l3": dict(
        cls="NearFieldV8FE",
        enc_channels=88, enc_layers=3, rf_channels=96, rf_freq=48,
        num_blocks=5, num_heads=4, attn_blocks=(0, 1, 2, 3, 4), act="lrelu",
        freq_power=1.0, use_tconv=False, use_weight_norm=True, in_mode="spec2",
    ),
    "v9_fe4ch_c88_f48_l3": dict(
        cls="NearFieldV8FE",
        enc_channels=88, enc_layers=3, rf_channels=96, rf_freq=48,
        num_blocks=5, num_heads=4, attn_blocks=(0, 1, 2, 3, 4), act="lrelu",
        freq_power=1.0, use_tconv=False, use_weight_norm=True, in_mode="spec4",
    ),
    "v9_fe4ch_c96_f48_l3": dict(
        cls="NearFieldV8FE",
        enc_channels=96, enc_layers=3, rf_channels=96, rf_freq=48,
        num_blocks=5, num_heads=4, attn_blocks=(0, 1, 2, 3, 4), act="lrelu",
        freq_power=1.0, use_tconv=False, use_weight_norm=True, in_mode="spec4",
    ),
    # v10 Best-of-All-Worlds: 6-ch Fast-Only Physics (tau=32ms, ZERO 200ms lag) + CausalDepthwiseTimeConv + Folded-BN + FP32 Head
    "v10_fast6_c80_f48_l3": dict(
        cls="NearFieldV8FE",
        enc_channels=80, enc_layers=3, rf_channels=92, rf_freq=48,
        num_blocks=5, num_heads=4, attn_blocks=(0, 1, 2, 3, 4), act="lrelu",
        freq_power=1.0, use_tconv=True, use_weight_norm=True, in_mode="fast6",
    ),
    "v10_fast6_c84_f48_l3": dict(
        cls="NearFieldV8FE",
        enc_channels=84, enc_layers=3, rf_channels=92, rf_freq=48,
        num_blocks=5, num_heads=4, attn_blocks=(0, 1, 2, 3, 4), act="lrelu",
        freq_power=1.0, use_tconv=True, use_weight_norm=True, in_mode="fast6",
    ),
    "v10_fast6_c88_f48_l3": dict(
        cls="NearFieldV8FE",
        enc_channels=88, enc_layers=3, rf_channels=96, rf_freq=48,
        num_blocks=5, num_heads=4, attn_blocks=(0, 1, 2, 3, 4), act="lrelu",
        freq_power=1.0, use_tconv=True, use_weight_norm=True, in_mode="fast6",
    ),
    # v11 Zero-Lag FastEnhancer-LinMask (spec2 + SiLU + WeightNorm + Folded-BN + FP32 Head, <= 0.90x Dabing 4T)
    "v11_fe2ch_c88_r96_silu": dict(
        cls="NearFieldV8FE",
        enc_channels=88, enc_layers=3, rf_channels=96, rf_freq=48,
        num_blocks=5, num_heads=4, attn_blocks=(0, 1, 2, 3, 4), act="silu",
        freq_power=1.0, use_tconv=False, use_weight_norm=True, in_mode="spec2",
    ),
    "v11_fe2ch_c96_r96_silu": dict(
        cls="NearFieldV8FE",
        enc_channels=96, enc_layers=3, rf_channels=96, rf_freq=48,
        num_blocks=5, num_heads=4, attn_blocks=(0, 1, 2, 3, 4), act="silu",
        freq_power=1.0, use_tconv=False, use_weight_norm=True, in_mode="spec2",
    ),
}


def build_model_v7(arch: str, **overrides) -> nn.Module:
    spec = dict(ARCH_PRESETS_V7[arch])
    cls_name = spec.pop("cls", "NearFieldV7BN")
    spec.update(overrides)
    if cls_name == "NearFieldV8FE":
        return NearFieldV8FE(**spec)
    return NearFieldV7BN(**spec)


class _StreamWrapV7(nn.Module):
    def __init__(self, model: NearFieldV7BN):
        super().__init__()
        self.model = model

    def forward(self, wav_in: Tensor, *caches: Tensor) -> tp.Tuple[Tensor, ...]:
        return self.model.forward_stream(wav_in, *caches)


def clone_model_v7(model: nn.Module) -> nn.Module:
    """Safe clone compatible with torch.nn.utils.parametrizations.weight_norm."""
    if hasattr(model, "_init_kwargs"):
        cloned = type(model)(**model._init_kwargs)
        cloned.load_state_dict(model.state_dict(), strict=True)
        return cloned
    return copy.deepcopy(model)


def export_streaming_onnx_v7(
    model: nn.Module,
    onnx_path: str,
    opset: int = 17,
    simplify: bool = True,
    verify_stream: bool = True,
) -> tp.Dict[str, tp.Any]:
    import onnx

    model_ref = model.to("cpu").eval()
    model_cpu = clone_model_v7(model_ref).to("cpu").eval()
    if hasattr(model_cpu, "fuse_for_export"):
        model_cpu.fuse_for_export()
    wrapper = _StreamWrapV7(model_cpu).eval()
    caches = model_cpu.init_stream_caches(torch.device("cpu"))
    wav_in = torch.zeros(1, model_cpu.hop_size, dtype=torch.float32)

    input_names = ["wav_in"] + [f"cache_in_{i}" for i in range(len(caches))]
    output_names = ["wav_out"] + [f"cache_out_{i}" for i in range(len(caches))]

    export_kwargs: tp.Dict[str, tp.Any] = dict(
        input_names=input_names,
        output_names=output_names,
        opset_version=opset,
        do_constant_folding=True,
    )
    if "dynamo" in inspect.signature(torch.onnx.export).parameters:
        export_kwargs["dynamo"] = False

    with torch.no_grad():
        torch.onnx.export(wrapper, (wav_in, *caches), onnx_path, **export_kwargs)

    m = onnx.load(onnx_path)
    if simplify:
        try:
            import onnxsim
            m_sim, ok = onnxsim.simplify(m)
            if ok:
                m = m_sim
        except Exception as e:
            print(f"[export_v7] onnxsim skipped: {e}", flush=True)
    if m.ir_version > 9:
        m.ir_version = 9
    onnx.save(m, onnx_path)

    info: tp.Dict[str, tp.Any] = {
        "params": sum(p.numel() for p in model_cpu.parameters()),
        "nodes": len(m.graph.node),
        "ir_version": m.ir_version,
        "opset": [o.version for o in m.opset_import],
    }
    if verify_stream:
        import numpy as np
        import onnxruntime as ort

        torch.manual_seed(0)
        x = torch.randn(1, 256 * 24, dtype=torch.float32) * 0.1
        with torch.no_grad():
            y_offline, _ = model_ref(x)
            y_offline = y_offline.squeeze(0).numpy()

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        sess = ort.InferenceSession(onnx_path, sess_options=opts, providers=["CPUExecutionProvider"])
        ins = {i.name: i for i in sess.get_inputs()}
        outs = [o.name for o in sess.get_outputs()]
        sc = {n: np.zeros(i.shape, np.float32) for n, i in ins.items() if n.startswith("cache")}
        xp = np.concatenate([x.squeeze(0).numpy(), np.zeros(512, np.float32)])
        ys = []
        for k in range(len(xp) // 256):
            feed = dict(sc)
            feed["wav_in"] = xp[k * 256 : (k + 1) * 256][None]
            res = dict(zip(outs, sess.run(outs, feed)))
            ys.append(res["wav_out"].reshape(-1))
            for c in sc:
                sc[c] = res[c.replace("_in", "_out")]
        y_stream = np.concatenate(ys)[256 : 256 + len(y_offline)]
        info["stream_max_abs_diff"] = float(np.max(np.abs(y_offline - y_stream)))
    return info
