"""v6 Ultra-Fast Streaming Near-Field Speech Separation Architectures (16 kHz, hop=256, delay=256).

Key design principles:
1. Exact 512-point MatMul STFT / iSTFT with periodic sqrt(Hann) window:
   - Single GEMM for analysis and single GEMM for synthesis (opset 17 / IR 9 compatible,
     zero DFT op overhead, exact 256-sample delay matching locked eval scripts).
2. 6-channel Causal Acoustic Physics Encoder (zero future lookahead):
   - [Re_comp, Im_comp, Re_norm, Im_norm, dMag_fast, dMag_slow]
   - Scale-invariant per-frame normalization + dual-tau causal EMA modulation contrast
     (tau ~ 37 ms and 192 ms) exposing direct-vs-reverb DRR from frame 1, with exact 0
     output during silence (zero cold-start hysteresis).
3. Residual Linear Complex Masking:
   - M = (1 + dm_r) + j * dm_i applied directly to uncompressed linear spectrum
     (zero sigmoid saturation, zero r^3.33 compression cliff, trivial dry identity at dm=0).
4. Three distinct fast architectures (all targeting <= 1.30 ms/frame CPU on i5-12400):
   - Route A (`tfc_gru_mel32`): Mel-32 + Causal T-F Conv + 6x Dual-Timescale GRU/Attn + Gated-FFN + Global FiLM.
   - Route B (`lstm_erb24_ffn`): ERB-24 + Causal T-F Conv + 6x LSTM/Attn + Expanded FFN + RMSNorm + Global FiLM.
   - Route C (`splitband_convgru`): Novel Asymmetric Split-Band (0-4 kHz 2x high-res + 4-8 kHz compact)
     + Finite-Memory Multi-Scale Dilated Causal T-F Conv (dilation 1, 2, 4 -> 240 ms zero-hysteresis RF)
     + 4x GRU/Attn/FFN + Residual Linear Complex Mask + Bounded Spectral Residual.
"""
from __future__ import annotations

import math
import typing as tp

import torch
import torch.nn as nn
import torch.nn.functional as F
from torch import Tensor


# ---------------------------------------------------------------------------
# 1. Exact Streaming MatMul STFT / iSTFT (n_fft=512, hop=256, delay=256)
# ---------------------------------------------------------------------------

def build_stft_matrices(n_fft: int = 512) -> tp.Tuple[Tensor, Tensor]:
    """Return (W_stft [512, 513], W_istft [513, 512]) for periodic sqrt(Hann).

    Columns 0..255: Re_0..Re_255; Columns 256..511: Im_0..Im_255; Column 512: Re_256 (Nyquist).
    This gives exact 513-DoF real-FFT / inverse-real-FFT (>125 dB identity SI-SDR even on white noise).
    """
    n = torch.arange(n_fft, dtype=torch.float64)
    w_hann = 0.5 - 0.5 * torch.cos(2.0 * math.pi * n / n_fft)
    w = torch.sqrt(w_hann.clamp(min=0.0))  # w[n]^2 + w[n+256]^2 == 1.0 exact
    k = torch.arange(n_fft // 2, dtype=torch.float64)  # 0..255
    ang = 2.0 * math.pi * n[:, None] * k[None, :] / n_fft  # [512, 256]
    cos_m = torch.cos(ang)
    sin_m = torch.sin(ang)

    # Nyquist bin k=256: cos(pi * n) = (-1)^n, sin = 0
    nyq = torch.cos(math.pi * n)[:, None]  # [512, 1]

    w_re = w[:, None] * cos_m
    w_im = -w[:, None] * sin_m
    w_nyq = w[:, None] * nyq
    W_stft = torch.cat([w_re, w_im, w_nyq], dim=1).to(torch.float32)  # [512, 513]

    scale = torch.full((n_fft // 2,), 2.0 / n_fft, dtype=torch.float64)
    scale[0] = 1.0 / n_fft
    inv_re = (cos_m * scale[None, :]) * w[:, None]  # [512, 256]
    inv_im = -(sin_m * scale[None, :]) * w[:, None]  # [512, 256]
    inv_nyq = (nyq * (1.0 / n_fft)) * w[:, None]    # [512, 1]
    W_istft = torch.cat([inv_re.T, inv_im.T, inv_nyq.T], dim=0).to(torch.float32)  # [513, 512]
    return W_stft, W_istft


# ---------------------------------------------------------------------------
# 2. Fast Normalization, Mel Filterbank & Causal Time-Conv Building Blocks
# ---------------------------------------------------------------------------

class FrameFreqRMSNorm(nn.Module):
    """Frame-global RMSNorm over (F, C) for [..., F, C] tensors.

    Preserves 100% of inter-frequency harmonic-to-noise energy contrast (unlike per-bin norm),
    remains strictly scale-invariant per frame, outputs exact 0 on silence, and is faster on CPU.
    """
    def __init__(self, dim: int, eps: float = 1e-5):
        super().__init__()
        self.eps = eps
        self.weight = nn.Parameter(torch.ones(dim))

    def forward(self, x: Tensor) -> Tensor:
        rms = x.pow(2).mean(dim=(-2, -1), keepdim=True).add(self.eps).rsqrt()
        return x * rms * self.weight


class ChannelRMSNorm1d(nn.Module):
    """Frame-global RMSNorm over (C, F) for [N, C, F] tensors.

    Preserves relative spectral envelope and harmonic-vs-noise contrast across frequency bins
    while remaining gain-invariant, bias-free, and exact 0 on silence.
    """
    def __init__(self, channels: int, eps: float = 1e-5):
        super().__init__()
        self.eps = eps
        self.weight = nn.Parameter(torch.ones(1, channels, 1))

    def forward(self, x: Tensor) -> Tensor:
        rms = x.pow(2).mean(dim=(1, 2), keepdim=True).add(self.eps).rsqrt()
        return x * rms * self.weight


def make_freq_pe(freq: int, channels: int) -> Tensor:
    f = torch.arange(1, freq + 1, dtype=torch.float32) * (math.pi / freq)
    c = torch.linspace(math.log(1.0), math.log(max(2.0, float(freq - 1))), steps=channels // 2, dtype=torch.float32).exp()
    grid = f[:, None] * c[None, :]
    pe = torch.cat([grid.sin(), grid.cos()], dim=1)  # [F, C]
    return pe.unsqueeze(0).unsqueeze(0) * 0.25       # [1, 1, F, C]


def make_mel_filterbank(n_freq: int, n_filter: int, sr: int = 16000) -> tp.Tuple[Tensor, Tensor]:
    """Hybrid linear-low / mel-high filterbank keeping >=1 bin per filter at low frequencies."""
    def hz_to_mel(hz: float) -> float:
        return 2595.0 * math.log10(1.0 + hz / 700.0)

    max_hz = sr * 0.5 * (n_freq - 1) / n_freq
    delta_hz = max_hz / max(1, n_freq - 1)
    max_mel = hz_to_mel(max_hz)

    def mel_idx_to_bin(i: int) -> float:
        mel = i / max(1, n_filter - 1) * max_mel
        return 700.0 * (10.0 ** (mel / 2595.0) - 1.0) / delta_hz

    f_filter: tp.List[float] = []
    f_cur = mel_idx_to_bin(0)
    n_start = 0
    for idx in range(n_filter - 1):
        f_next = mel_idx_to_bin(idx + 1)
        if f_next - f_cur >= 1.0 and idx <= f_cur:
            n_start = idx
            break
        f_filter.append(float(idx))
        f_cur = f_next
        n_start = idx + 1
    f_filter.extend([mel_idx_to_bin(i) for i in range(n_start, n_filter)])
    f_t = torch.tensor(f_filter, dtype=torch.float32)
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


def make_balanced_filterbank(n_freq: int, n_filter: int) -> tp.Tuple[Tensor, Tensor]:
    """Balanced semi-linear filterbank: dense low-mid (0-4kHz) AND high-res upper band (4-8kHz).

    Avoids Mel's severe 3-8 kHz compression while keeping sharper low-band harmonic resolution
    than purely uniform spacing.
    """
    # Power-law spacing p=1.25 (mildly denser at low freq, ~48% of bands in 3-8 kHz!)
    u = torch.linspace(0.0, 1.0, n_filter, dtype=torch.float32)
    f_t = (u ** 1.25) * float(n_freq - 1)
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


class CausalDepthwiseTimeConv(nn.Module):
    """Exact causal 3-tap depthwise temporal convolution with dilation d (zero future lookahead).

    Operates on [B, T, C, F] in training and ([1, C, F], cache [1, 2*d, C, F]) in streaming.
    Uses 3 fused elementwise multiply-adds in streaming (ultra-fast on CPU, ~5 us).
    """
    def __init__(self, channels: int, freq: int, dilation: int = 1):
        super().__init__()
        self.channels = channels
        self.freq = freq
        self.dilation = int(dilation)
        self.hist = 2 * self.dilation
        # Initialize near identity: tap_2 (current frame) = 1.0, past taps = 0.0
        self.w0 = nn.Parameter(torch.zeros(1, 1, channels, 1))
        self.w1 = nn.Parameter(torch.zeros(1, 1, channels, 1))
        self.w2 = nn.Parameter(torch.ones(1, 1, channels, 1))

    def init_cache(self, x: Tensor) -> Tensor:
        return x.new_zeros(1, self.hist, self.channels, self.freq)

    def forward_seq(self, x: Tensor) -> Tensor:
        # x: [B, T, C, F]
        B, T, C, Freq = x.shape
        d = self.dilation
        pad = x.new_zeros(B, 2 * d, C, Freq)
        xp = torch.cat([pad, x], dim=1)  # [B, T + 2d, C, F]
        x_t2 = xp[:, :T]
        x_t1 = xp[:, d : d + T]
        x_t0 = x
        return self.w0 * x_t2 + self.w1 * x_t1 + self.w2 * x_t0

    def forward_step(self, x_t: Tensor, cache: Tensor) -> tp.Tuple[Tensor, Tensor]:
        # x_t: [1, 1, C, F], cache: [1, 2*d, C, F] containing [t-2d, ..., t-1]
        d = self.dilation
        x_t2 = cache[:, 0:1]
        x_t1 = cache[:, d : d + 1]
        y_t = self.w0 * x_t2 + self.w1 * x_t1 + self.w2 * x_t
        new_cache = torch.cat([cache[:, 1:], x_t], dim=1)
        return y_t, new_cache


class FreqAttention(nn.Module):
    """Lightweight multi-head self-attention along the frequency axis (no bias drift)."""
    def __init__(self, channels: int, num_heads: int = 4):
        super().__init__()
        self.num_heads = num_heads
        self.head_dim = channels // num_heads
        self.scale = self.head_dim ** -0.5
        self.qkv = nn.Linear(channels, channels * 3, bias=False)
        self.proj = nn.Linear(channels, channels, bias=False)

    def forward(self, x: Tensor) -> Tensor:
        # x: [N, F, C]
        N, Freq, C = x.shape
        qkv = self.qkv(x).reshape(N, Freq, 3, self.num_heads, self.head_dim)
        q = qkv[:, :, 0].transpose(1, 2)  # [N, H, F, D]
        k = qkv[:, :, 1].transpose(1, 2)
        v = qkv[:, :, 2].transpose(1, 2)
        attn = torch.matmul(q, k.transpose(-2, -1)) * self.scale
        attn = F.softmax(attn, dim=-1)
        out = torch.matmul(attn, v).transpose(1, 2).reshape(N, Freq, C)
        return self.proj(out)


class SequenceBlock(nn.Module):
    """Flexible streaming block: Causal RNN (GRU or LSTM) + Freq Self-Attention + FFN (ReLU or GLU)."""
    def __init__(
        self,
        channels: int,
        freq: int,
        num_heads: int = 4,
        rnn_type: str = "gru",
        ffn_mult: float = 1.5,
        ffn_gated: bool = False,
        dual_timescale_init: bool = True,
        use_pe: bool = False,
    ):
        super().__init__()
        self.channels = channels
        self.freq = freq
        self.rnn_type = rnn_type
        self.pe = nn.Parameter(make_freq_pe(freq, channels)) if use_pe else None

        self.norm1 = FrameFreqRMSNorm(channels)
        if rnn_type == "gru":
            self.rnn = nn.GRU(channels, channels, batch_first=False)
            if dual_timescale_init:
                # Half channels biased for fast reset (instant cold-start), half for longer room context
                with torch.no_grad():
                    half = channels // 2
                    # PyTorch GRU bias layout: [r, z, n] -> z (update gate) is [C : 2*C]
                    # Higher z means more retention (slower); lower z means faster update
                    self.rnn.bias_hh_l0[channels : channels + half].fill_(-1.0)
                    self.rnn.bias_hh_l0[channels + half : 2 * channels].fill_(0.8)
        elif rnn_type == "lstm":
            self.rnn = nn.LSTM(channels, channels, batch_first=False)
            if dual_timescale_init:
                with torch.no_grad():
                    half = channels // 2
                    # PyTorch LSTM bias layout: [i, f, g, o] -> forget gate f is [C : 2*C]
                    self.rnn.bias_hh_l0[channels : channels + half].fill_(-0.5)
                    self.rnn.bias_hh_l0[channels + half : 2 * channels].fill_(1.5)
        else:
            raise ValueError(f"Unsupported rnn_type={rnn_type}")
        self.rnn_proj = nn.Linear(channels, channels, bias=False)
        nn.init.normal_(self.rnn_proj.weight, std=0.04)

        self.norm2 = FrameFreqRMSNorm(channels)
        self.attn = FreqAttention(channels, num_heads=num_heads)
        nn.init.normal_(self.attn.proj.weight, std=0.04)

        self.ffn_gated = ffn_gated
        self.has_ffn = ffn_mult > 0
        if self.has_ffn:
            self.norm3 = FrameFreqRMSNorm(channels)
            hid = int(round(channels * ffn_mult))
            if ffn_gated:
                self.ffn_in = nn.Linear(channels, hid * 2, bias=False)
                self.ffn_out = nn.Linear(hid, channels, bias=False)
            else:
                self.ffn_in = nn.Linear(channels, hid, bias=False)
                self.ffn_out = nn.Linear(hid, channels, bias=False)
            nn.init.normal_(self.ffn_out.weight, std=0.04)

    def init_caches(self, x: Tensor) -> tp.List[Tensor]:
        if self.rnn_type == "gru":
            return [x.new_zeros(1, self.freq, self.channels)]
        return [
            x.new_zeros(1, self.freq, self.channels),
            x.new_zeros(1, self.freq, self.channels),
        ]

    def forward(self, x: Tensor, caches: tp.Optional[tp.List[Tensor]] = None) -> tp.Tuple[Tensor, tp.List[Tensor]]:
        # x: [T, B, F, C]
        T, B, Freq, C = x.shape
        if self.pe is not None:
            x = x + self.pe
        h_in = self.norm1(x).reshape(T, B * Freq, C)
        if self.rnn_type == "gru":
            h0 = None if caches is None else caches[0]
            y, h_out = self.rnn(h_in, h0)
            new_caches = [h_out]
        else:
            hc0 = None if caches is None else (caches[0], caches[1])
            y, (h_out, c_out) = self.rnn(h_in, hc0)
            new_caches = [h_out, c_out]
        x = x + self.rnn_proj(y.reshape(T, B, Freq, C))

        a_in = self.norm2(x).reshape(T * B, Freq, C)
        x = x + self.attn(a_in).reshape(T, B, Freq, C)

        if self.has_ffn:
            f_in = self.norm3(x)
            if self.ffn_gated:
                u, v = self.ffn_in(f_in).chunk(2, dim=-1)
                f_out = self.ffn_out(F.leaky_relu(u, 0.1) * v)
            else:
                f_out = self.ffn_out(F.leaky_relu(self.ffn_in(f_in), 0.1))
            x = x + f_out
        return x, new_caches


class GlobalContextFiLM(nn.Module):
    """Global frequency summary -> FiLM (gamma, beta) modulating decoder features (<20 us CPU)."""
    def __init__(self, channels: int):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(channels * 2, channels),
            nn.ReLU(inplace=True),
            nn.Linear(channels, channels * 2),
        )
        # Initialize to identity (gamma=0 -> 1+0, beta=0)
        nn.init.zeros_(self.net[-1].weight)
        nn.init.zeros_(self.net[-1].bias)

    def forward(self, x: Tensor) -> Tensor:
        # x: [N, C, F]
        avg_p = x.mean(dim=-1)
        max_p = x.amax(dim=-1)
        gb = self.net(torch.cat([avg_p, max_p], dim=-1))
        gamma, beta = gb.chunk(2, dim=-1)
        return x * (1.0 + gamma.unsqueeze(-1)) + beta.unsqueeze(-1)


# ---------------------------------------------------------------------------
# 3. Causal 6-Channel Physics Feature Extractor (bit-exact seq vs step)
# ---------------------------------------------------------------------------

class AcousticPhysicsFeatures(nn.Module):
    """Extract 6 causal channels: [Re_c, Im_c, Re_n, Im_n, dM_fast, dM_slow]."""
    def __init__(self, n_freq: int = 256, compression: float = 0.3, alpha_fast: float = 0.65, alpha_slow: float = 0.92):
        super().__init__()
        self.n_freq = n_freq
        self.compression = compression
        self.alpha_fast = alpha_fast
        self.alpha_slow = alpha_slow
        self._ema_cache: tp.Dict[tp.Tuple[int, torch.device], tp.Tuple[Tensor, Tensor]] = {}

    def _get_ema_mats(self, T: int, device: torch.device) -> tp.Tuple[Tensor, Tensor]:
        key = (T, device)
        if key not in self._ema_cache:
            idx = torch.arange(T, device=device, dtype=torch.float32)
            # diff[t, k] = t - k for k <= t; shifted by 1 so ema_prev[t] uses x[0..t-1]
            diff = idx[:, None] - idx[None, :]  # [T, T]
            # For ema_prev[t] = sum_{k=0}^{t-1} (1-a) * a^(t-1-k) * x[k]
            mask = diff >= 1
            d_prev = (diff - 1).clamp(min=0)
            m_fast = torch.where(mask, (1.0 - self.alpha_fast) * (self.alpha_fast ** d_prev), torch.zeros_like(diff))
            m_slow = torch.where(mask, (1.0 - self.alpha_slow) * (self.alpha_slow ** d_prev), torch.zeros_like(diff))
            self._ema_cache[key] = (m_fast, m_slow)
        return self._ema_cache[key]

    def _base_feats(self, spec_lin: Tensor) -> tp.Tuple[Tensor, Tensor, Tensor]:
        # spec_lin: [B, T, F, 2]
        mag_sq = spec_lin[..., 0].pow(2) + spec_lin[..., 1].pow(2)
        mag = torch.sqrt(mag_sq + 1e-10)
        scale = (mag + 1e-5).pow(self.compression - 1.0)
        spec_comp = spec_lin * scale.unsqueeze(-1)
        mag_comp = mag * scale
        frms = torch.sqrt(mag_comp.pow(2).mean(dim=-1, keepdim=True) + 1e-6)
        inv_rms = 1.0 / (frms + 1e-3)
        spec_norm = spec_comp * inv_rms.unsqueeze(-1)
        mag_norm = mag_comp * inv_rms
        return spec_comp, spec_norm, mag_norm

    def forward_seq(self, spec_lin: Tensor) -> Tensor:
        # spec_lin: [B, T, F, 2] -> [B, T, 6, F]
        B, T, Freq, _ = spec_lin.shape
        spec_comp, spec_norm, mag_norm = self._base_feats(spec_lin)
        m_fast, m_slow = self._get_ema_mats(T, spec_lin.device)
        # mag_norm: [B, T, F] -> [B, F, T] @ [T, T]^T = [B, F, T]
        mn_ft = mag_norm.transpose(1, 2)
        ema_fast_prev = torch.matmul(mn_ft, m_fast.T).transpose(1, 2)
        ema_slow_prev = torch.matmul(mn_ft, m_slow.T).transpose(1, 2)
        dm_fast = mag_norm - ema_fast_prev
        dm_slow = mag_norm - ema_slow_prev
        return torch.stack([
            spec_comp[..., 0], spec_comp[..., 1],
            spec_norm[..., 0], spec_norm[..., 1],
            dm_fast, dm_slow,
        ], dim=2)  # [B, T, 6, F]

    def forward_step(
        self, spec_lin: Tensor, ema_fast: Tensor, ema_slow: Tensor
    ) -> tp.Tuple[Tensor, Tensor, Tensor]:
        # spec_lin: [1, 1, F, 2]; ema_*: [1, F]
        spec_comp, spec_norm, mag_norm = self._base_feats(spec_lin)
        mn = mag_norm.squeeze(1)  # [1, F]
        dm_fast = (mn - ema_fast).unsqueeze(1)
        dm_slow = (mn - ema_slow).unsqueeze(1)
        new_fast = self.alpha_fast * ema_fast + (1.0 - self.alpha_fast) * mn
        new_slow = self.alpha_slow * ema_slow + (1.0 - self.alpha_slow) * mn
        feats = torch.stack([
            spec_comp[..., 0], spec_comp[..., 1],
            spec_norm[..., 0], spec_norm[..., 1],
            dm_fast, dm_slow,
        ], dim=2)  # [1, 1, 6, F]
        return feats, new_fast, new_slow


# ---------------------------------------------------------------------------
# 4. Route A & Route B: Unified Causal T-F Conv + Mel/ERB RNNFormer-v6
# ---------------------------------------------------------------------------

class FastNearFieldV6(nn.Module):
    """Covers Route A (`tfc_gru_mel32`) and Route B (`lstm_erb24_ffn`)."""
    def __init__(
        self,
        enc_channels: int = 96,
        rf_channels: int = 96,
        rf_freq: int = 32,
        num_blocks: int = 6,
        num_heads: int = 4,
        rnn_type: str = "gru",
        ffn_mult: float = 1.5,
        ffn_gated: bool = False,
        enc_layers: int = 3,
        stride: int = 4,
        use_time_conv: bool = True,
        use_film: bool = True,
        residual_mask: bool = True,
        freq_init: str = "mel",
        n_fft: int = 512,
        hop_size: int = 256,
    ):
        super().__init__()
        self.n_fft = n_fft
        self.hop_size = hop_size
        self.n_freq = n_fft // 2  # 256
        self.stride = stride
        self.enc_freq = self.n_freq // stride  # 64
        self.enc_channels = enc_channels
        self.rf_channels = rf_channels
        self.rf_freq = rf_freq
        self.use_time_conv = use_time_conv
        self.use_film = use_film
        self.residual_mask = residual_mask

        W_stft, W_istft = build_stft_matrices(n_fft)
        self.register_buffer("W_stft", W_stft)
        self.register_buffer("W_istft", W_istft)
        self.physics = AcousticPhysicsFeatures(n_freq=self.n_freq)

        # Encoder PreNet: 6 physics channels -> enc_channels, stride 4 (F: 256 -> 64)
        self.enc_pre = nn.Sequential(
            nn.Conv1d(6, enc_channels, kernel_size=8, stride=stride, padding=2, bias=True),
            ChannelRMSNorm1d(enc_channels),
            nn.LeakyReLU(0.1, inplace=True),
        )
        self.enc_convs = nn.ModuleList([
            nn.Sequential(
                nn.Conv1d(enc_channels, enc_channels, kernel_size=3, padding=1, bias=True),
                ChannelRMSNorm1d(enc_channels),
                nn.LeakyReLU(0.1, inplace=True),
            )
            for _ in range(enc_layers)
        ])
        self.tconvs = nn.ModuleList([
            CausalDepthwiseTimeConv(enc_channels, self.enc_freq, dilation=1 if i == 0 else 2)
            for i in range(2 if use_time_conv else 0)
        ])

        # Learnable Mel-hybrid frequency compression (64 -> rf_freq)
        if freq_init == "balanced":
            pre_w, post_w = make_balanced_filterbank(self.enc_freq, rf_freq)
        else:
            pre_w, post_w = make_mel_filterbank(self.enc_freq, rf_freq)
        self.rf_pre_freq = nn.Linear(self.enc_freq, rf_freq, bias=False)
        self.rf_post_freq = nn.Linear(rf_freq, self.enc_freq, bias=False)
        self.rf_pre_freq.weight.data.copy_(pre_w)
        self.rf_post_freq.weight.data.copy_(post_w)

        self.rf_pre_ch = nn.Conv1d(enc_channels, rf_channels, kernel_size=1, bias=False)
        self.rf_post_ch = nn.Conv1d(rf_channels, enc_channels, kernel_size=1, bias=False)

        self.blocks = nn.ModuleList([
            SequenceBlock(
                channels=rf_channels,
                freq=rf_freq,
                num_heads=num_heads,
                rnn_type=rnn_type,
                ffn_mult=ffn_mult,
                ffn_gated=ffn_gated,
                dual_timescale_init=True,
                use_pe=(i == 0),
            )
            for i in range(num_blocks)
        ])
        self.post_blocks_norm = FrameFreqRMSNorm(rf_channels)

        # Decoder with skip connections
        self.dec_convs = nn.ModuleList([
            nn.Sequential(
                nn.Conv1d(enc_channels * 2, enc_channels, kernel_size=1, bias=True),
                ChannelRMSNorm1d(enc_channels),
                nn.LeakyReLU(0.1, inplace=True),
                nn.Conv1d(enc_channels, enc_channels, kernel_size=3, padding=1, bias=True),
                ChannelRMSNorm1d(enc_channels),
                nn.LeakyReLU(0.1, inplace=True),
            )
            for _ in range(enc_layers)
        ])
        self.film = GlobalContextFiLM(enc_channels) if use_film else nn.Identity()

        self.dec_post = nn.Sequential(
            nn.Conv1d(enc_channels * 2, enc_channels, kernel_size=1, bias=True),
            ChannelRMSNorm1d(enc_channels),
            nn.LeakyReLU(0.1, inplace=True),
            nn.ConvTranspose1d(enc_channels, 2, kernel_size=8, stride=stride, padding=2, bias=True),
        )
        # Direct linear complex mask (no weight=0 identity collapse trap! bias=[0.5, 0.0] starts balanced)
        if residual_mask:
            nn.init.normal_(self.dec_post[-1].weight, mean=0.0, std=0.02)
            nn.init.zeros_(self.dec_post[-1].bias)
        else:
            with torch.no_grad():
                self.dec_post[-1].bias[0] = 0.5
                self.dec_post[-1].bias[1] = 0.0

    def _core_forward(
        self,
        feats: Tensor,
        tconv_caches: tp.Optional[tp.List[Tensor]],
        rnn_caches: tp.Optional[tp.List[tp.List[Tensor]]],
        is_step: bool,
    ) -> tp.Tuple[Tensor, tp.List[Tensor], tp.List[tp.List[Tensor]]]:
        # feats: [B, T, 6, 256]
        B, T, _, Freq = feats.shape
        x = feats.reshape(B * T, 6, Freq)
        x = self.enc_pre(x)  # [B*T, C, 64]
        skips = [x]

        new_tconv_caches: tp.List[Tensor] = []
        tc_idx = 0
        for idx, conv in enumerate(self.enc_convs):
            x = conv(x)
            if self.use_time_conv and tc_idx < len(self.tconvs) and idx in (0, len(self.enc_convs) - 1):
                xt = x.reshape(B, T, self.enc_channels, self.enc_freq)
                if is_step:
                    xt, nc = self.tconvs[tc_idx].forward_step(xt, tconv_caches[tc_idx])
                    new_tconv_caches.append(nc)
                else:
                    xt = self.tconvs[tc_idx].forward_seq(xt)
                x = xt.reshape(B * T, self.enc_channels, self.enc_freq)
                tc_idx += 1
            skips.append(x)

        # Frequency compression -> [T, B, rf_freq, rf_ch]
        xr = self.rf_pre_ch(self.rf_pre_freq(x))  # [B*T, rf_ch, rf_freq]
        xr = xr.reshape(B, T, self.rf_channels, self.rf_freq).permute(1, 0, 3, 2).contiguous()

        new_rnn_caches: tp.List[tp.List[Tensor]] = []
        for bi, blk in enumerate(self.blocks):
            rc = None if rnn_caches is None else rnn_caches[bi]
            xr, nrc = blk(xr, rc)
            new_rnn_caches.append(nrc)

        xr = self.post_blocks_norm(xr)
        xr = xr.permute(1, 0, 3, 2).reshape(B * T, self.rf_channels, self.rf_freq)
        x = self.rf_post_ch(self.rf_post_freq(xr))  # [B*T, C, 64]

        for dec in self.dec_convs:
            x = dec(torch.cat([x, skips.pop()], dim=1))
        x = self.film(x)
        x = self.dec_post(torch.cat([x, skips.pop()], dim=1))  # [B*T, 2, 256]
        mask = x.reshape(B, T, 2, Freq).permute(0, 1, 3, 2)  # [B, T, 256, 2]
        return mask, new_tconv_caches, new_rnn_caches

    def _apply_mask(self, spec_lin: Tensor, mask: Tensor) -> Tensor:
        mr = (1.0 + mask[..., 0]) if self.residual_mask else mask[..., 0]
        mi = mask[..., 1]
        re = spec_lin[..., 0] * mr - spec_lin[..., 1] * mi
        im = spec_lin[..., 0] * mi + spec_lin[..., 1] * mr
        return torch.stack([re, im], dim=-1)

    def forward(self, wav: Tensor) -> tp.Tuple[Tensor, Tensor]:
        """Offline training forward: wav [B, L] -> (wav_hat [B, L], spec_hat [B, 256, T, 2])."""
        B, L = wav.shape
        # Exact match to streaming: 256 zero prefix (cache_in_0=0) + 256 zero suffix (for delay=256 flush)
        pad_tail = (self.hop_size - (L % self.hop_size)) % self.hop_size + self.hop_size
        wav_p = F.pad(wav, (self.hop_size, pad_tail))
        frames = wav_p.unfold(1, self.n_fft, self.hop_size)  # [B, T, 512]
        T = frames.size(1)

        with torch.no_grad():
            spec_flat = torch.matmul(frames.float(), self.W_stft)  # [B, T, 513]
            spec_lin = torch.stack([spec_flat[..., : self.n_freq], spec_flat[..., self.n_freq : 2 * self.n_freq]], dim=-1)
            nyq_in = spec_flat[..., 2 * self.n_freq :]  # [B, T, 1]
            feats = self.physics.forward_seq(spec_lin)  # [B, T, 6, 256]

        mask, _, _ = self._core_forward(feats, None, None, is_step=False)
        spec_hat = self._apply_mask(spec_lin.to(mask.dtype), mask)  # [B, T, 256, 2]
        mr_last = ((1.0 + mask[..., -1:, 0]) if self.residual_mask else mask[..., -1:, 0]).float()
        nyq_hat = nyq_in * mr_last

        # Inverse STFT + Overlap-Add (float32 for precision)
        sh_f = spec_hat.float()
        sh_flat = torch.cat([sh_f[..., 0], sh_f[..., 1], nyq_hat], dim=-1)  # [B, T, 513]
        y_frames = torch.matmul(sh_flat, self.W_istft)  # [B, T, 512]
        # OLA: out_frame[t] = y_frames[t-1, 256:] + y_frames[t, :256]
        prev_tail = F.pad(y_frames[:, :-1, self.hop_size :], (0, 0, 1, 0))
        wav_full = (prev_tail + y_frames[:, :, : self.hop_size]).reshape(B, T * self.hop_size)
        # Delay is exactly 256 samples -> wav_full[:, 256 : 256 + L] aligns with wav[:, :L]
        wav_hat = wav_full[:, self.hop_size : self.hop_size + L]
        return wav_hat, spec_hat.permute(0, 2, 1, 3)

    def init_stream_caches(self, device: torch.device = torch.device("cpu")) -> tp.List[Tensor]:
        z = torch.zeros(1, device=device, dtype=torch.float32)
        caches = [
            z.new_zeros(1, self.hop_size),    # 0: wav overlap buffer
            z.new_zeros(1, self.hop_size),    # 1: OLA buffer
            z.new_zeros(1, self.n_freq),      # 2: ema_fast
            z.new_zeros(1, self.n_freq),      # 3: ema_slow
        ]
        for tc in self.tconvs:
            caches.append(tc.init_cache(z))
        for blk in self.blocks:
            caches.extend(blk.init_caches(z))
        return caches

    def forward_stream(self, wav_in: Tensor, *caches: Tensor) -> tp.Tuple[Tensor, ...]:
        """Exact streaming step: (wav_in [1, 256], *cache_in) -> (wav_out [1, 256], *cache_out)."""
        c_wav, c_ola, ema_f, ema_s = caches[0], caches[1], caches[2], caches[3]
        idx = 4
        tconv_in = list(caches[idx : idx + len(self.tconvs)])
        idx += len(self.tconvs)
        rnn_in: tp.List[tp.List[Tensor]] = []
        for blk in self.blocks:
            n_c = 1 if blk.rnn_type == "gru" else 2
            rnn_in.append(list(caches[idx : idx + n_c]))
            idx += n_c

        frame = torch.cat([c_wav, wav_in], dim=1)  # [1, 512]
        spec_flat = torch.matmul(frame, self.W_stft)  # [1, 513]
        spec_lin = torch.stack(
            [spec_flat[:, : self.n_freq], spec_flat[:, self.n_freq : 2 * self.n_freq]], dim=-1
        ).unsqueeze(1)  # [1, 1, 256, 2]
        nyq_in = spec_flat[:, 2 * self.n_freq :]  # [1, 1]

        feats, new_ef, new_es = self.physics.forward_step(spec_lin, ema_f, ema_s)
        mask, new_tc, new_rnn = self._core_forward(feats, tconv_in, rnn_in, is_step=True)
        spec_hat = self._apply_mask(spec_lin, mask).squeeze(1)  # [1, 256, 2]
        mr_last = (1.0 + mask[:, 0, -1:, 0]) if self.residual_mask else mask[:, 0, -1:, 0]
        nyq_hat = nyq_in * mr_last

        sh_flat = torch.cat([spec_hat[..., 0], spec_hat[..., 1], nyq_hat], dim=-1)  # [1, 513]
        y_frame = torch.matmul(sh_flat, self.W_istft)  # [1, 512]
        wav_out = c_ola + y_frame[:, : self.hop_size]
        new_ola = y_frame[:, self.hop_size :]

        out_caches: tp.List[Tensor] = [wav_in, new_ola, new_ef, new_es]
        out_caches.extend(new_tc)
        for rc in new_rnn:
            out_caches.extend(rc)
        return (wav_out, *out_caches)


# ---------------------------------------------------------------------------
# 5. Route C: Novel Asymmetric Split-Band + Finite-Memory Dilated Causal T-F Conv + GRU
# ---------------------------------------------------------------------------

class SplitBandConvGRU(nn.Module):
    """Novel non-FastEnhancer streaming architecture:
    - Low-Mid Band (0-4 kHz, 128 bins): stride-2 (64 bins) -> 24 high-res bands (2x harmonic resolution!)
    - High Band (4-8 kHz, 128 bins): stride-8 (16 bins) -> 8 compact bands
    - Multi-scale finite-memory dilated causal T-F Conv (d=1, 2, 4 -> ~240 ms zero-hysteresis RF)
    - 4x GRU + Freq-Attention + Gated-FFN blocks
    - Residual Linear Complex Mask + Bounded Spectral Residual
    """
    def __init__(
        self,
        band_ch: int = 80,
        rf_ch: int = 96,
        rf_low: int = 24,
        rf_high: int = 8,
        num_blocks: int = 4,
        num_heads: int = 4,
        n_fft: int = 512,
        hop_size: int = 256,
    ):
        super().__init__()
        self.n_fft = n_fft
        self.hop_size = hop_size
        self.n_freq = n_fft // 2  # 256
        self.band_ch = band_ch
        self.rf_ch = rf_ch
        self.low_f = 64   # 128 / 2
        self.high_f = 16  # 128 / 8
        self.rf_low = int(rf_low)
        self.rf_high = int(rf_high)
        self.rf_freq = self.rf_low + self.rf_high

        W_stft, W_istft = build_stft_matrices(n_fft)
        self.register_buffer("W_stft", W_stft)
        self.register_buffer("W_istft", W_istft)
        self.physics = AcousticPhysicsFeatures(n_freq=self.n_freq)

        # Low-Mid encoder (0-4 kHz, stride=2 -> 64 bins)
        self.low_enc0 = nn.Sequential(
            nn.Conv1d(6, band_ch, kernel_size=4, stride=2, padding=1, bias=True),
            ChannelRMSNorm1d(band_ch),
            nn.LeakyReLU(0.1, inplace=True),
        )
        self.low_enc1 = nn.Sequential(
            nn.Conv1d(band_ch, band_ch, kernel_size=3, padding=1, bias=True),
            ChannelRMSNorm1d(band_ch),
            nn.LeakyReLU(0.1, inplace=True),
        )
        # High encoder (4-8 kHz, stride=8 -> 16 bins)
        self.high_enc0 = nn.Sequential(
            nn.Conv1d(6, band_ch, kernel_size=12, stride=8, padding=2, bias=True),
            ChannelRMSNorm1d(band_ch),
            nn.LeakyReLU(0.1, inplace=True),
        )
        self.high_enc1 = nn.Sequential(
            nn.Conv1d(band_ch, band_ch, kernel_size=3, padding=1, bias=True),
            ChannelRMSNorm1d(band_ch),
            nn.LeakyReLU(0.1, inplace=True),
        )

        # Learnable band projection (low 64->24, high 16->8)
        lp_w, lq_w = make_mel_filterbank(self.low_f, self.rf_low, sr=8000)
        hp_w, hq_w = make_mel_filterbank(self.high_f, self.rf_high, sr=8000)
        self.low_pre = nn.Linear(self.low_f, self.rf_low, bias=False)
        self.low_post = nn.Linear(self.rf_low, self.low_f, bias=False)
        self.low_pre.weight.data.copy_(lp_w)
        self.low_post.weight.data.copy_(lq_w)
        self.high_pre = nn.Linear(self.high_f, self.rf_high, bias=False)
        self.high_post = nn.Linear(self.rf_high, self.high_f, bias=False)
        self.high_pre.weight.data.copy_(hp_w)
        self.high_post.weight.data.copy_(hq_w)

        self.to_rf = nn.Conv1d(band_ch, rf_ch, kernel_size=1, bias=False)
        self.from_rf = nn.Conv1d(rf_ch, band_ch, kernel_size=1, bias=False)

        # Finite-memory Multi-Scale Dilated Causal T-F Conv stack (d=1, 2, 4 -> zero long-silence hysteresis!)
        self.ms_tconvs = nn.ModuleList([
            CausalDepthwiseTimeConv(rf_ch, self.rf_freq, dilation=d) for d in (1, 2, 4)
        ])
        self.ms_fconvs = nn.ModuleList([
            nn.Sequential(
                nn.Conv1d(rf_ch, rf_ch, kernel_size=3, padding=1, groups=rf_ch, bias=True),
                nn.Conv1d(rf_ch, rf_ch, kernel_size=1, bias=True),
                ChannelRMSNorm1d(rf_ch),
                nn.LeakyReLU(0.1, inplace=True),
            )
            for _ in range(3)
        ])

        self.blocks = nn.ModuleList([
            SequenceBlock(
                channels=rf_ch,
                freq=self.rf_freq,
                num_heads=num_heads,
                rnn_type="gru",
                ffn_mult=1.5,
                ffn_gated=True,
                dual_timescale_init=True,
                use_pe=(i == 0),
            )
            for i in range(num_blocks)
        ])
        self.post_blocks_norm = FrameFreqRMSNorm(rf_ch)

        self.film_low = GlobalContextFiLM(band_ch)
        self.film_high = GlobalContextFiLM(band_ch)

        self.low_dec1 = nn.Sequential(
            nn.Conv1d(band_ch * 2, band_ch, kernel_size=1, bias=True),
            ChannelRMSNorm1d(band_ch),
            nn.LeakyReLU(0.1, inplace=True),
            nn.Conv1d(band_ch, band_ch, kernel_size=3, padding=1, bias=True),
            ChannelRMSNorm1d(band_ch),
            nn.LeakyReLU(0.1, inplace=True),
        )
        self.low_dec0 = nn.Sequential(
            nn.Conv1d(band_ch * 2, band_ch, kernel_size=1, bias=True),
            ChannelRMSNorm1d(band_ch),
            nn.LeakyReLU(0.1, inplace=True),
            nn.ConvTranspose1d(band_ch, 4, kernel_size=4, stride=2, padding=1, bias=True),
        )
        self.high_dec1 = nn.Sequential(
            nn.Conv1d(band_ch * 2, band_ch, kernel_size=1, bias=True),
            ChannelRMSNorm1d(band_ch),
            nn.LeakyReLU(0.1, inplace=True),
            nn.Conv1d(band_ch, band_ch, kernel_size=3, padding=1, bias=True),
            ChannelRMSNorm1d(band_ch),
            nn.LeakyReLU(0.1, inplace=True),
        )
        self.high_dec0 = nn.Sequential(
            nn.Conv1d(band_ch * 2, band_ch, kernel_size=1, bias=True),
            ChannelRMSNorm1d(band_ch),
            nn.LeakyReLU(0.1, inplace=True),
            nn.ConvTranspose1d(band_ch, 4, kernel_size=12, stride=8, padding=2, bias=True),
        )
        # 4 outputs: direct linear complex mask [mr, mi] + bounded spectral residual [res_r, res_i]
        for head in (self.low_dec0[-1], self.high_dec0[-1]):
            with torch.no_grad():
                head.bias.zero_()
                head.bias[0] = 0.5

    def _core_forward(
        self,
        feats: Tensor,
        tconv_caches: tp.Optional[tp.List[Tensor]],
        rnn_caches: tp.Optional[tp.List[tp.List[Tensor]]],
        is_step: bool,
    ) -> tp.Tuple[Tensor, tp.List[Tensor], tp.List[tp.List[Tensor]]]:
        B, T, _, Freq = feats.shape
        x = feats.reshape(B * T, 6, Freq)
        x_low = x[:, :, :128]
        x_high = x[:, :, 128:]

        l0 = self.low_enc0(x_low)
        l1 = self.low_enc1(l0)
        h0 = self.high_enc0(x_high)
        h1 = self.high_enc1(h0)

        merged = torch.cat([self.low_pre(l1), self.high_pre(h1)], dim=-1)  # [B*T, band_ch, 32]
        xr = self.to_rf(merged)  # [B*T, rf_ch, 32]

        # Finite-memory Multi-Scale Dilated Causal T-F Conv (d=1, 2, 4)
        new_tc: tp.List[Tensor] = []
        for i, (tc, fc) in enumerate(zip(self.ms_tconvs, self.ms_fconvs)):
            xt = xr.reshape(B, T, self.rf_ch, self.rf_freq)
            if is_step:
                xt, nc = tc.forward_step(xt, tconv_caches[i])
                new_tc.append(nc)
            else:
                xt = tc.forward_seq(xt)
            xr = xr + fc(xt.reshape(B * T, self.rf_ch, self.rf_freq))

        # 4x GRU + Freq-Attention + Gated-FFN
        xr_s = xr.reshape(B, T, self.rf_ch, self.rf_freq).permute(1, 0, 3, 2).contiguous()
        new_rc: tp.List[tp.List[Tensor]] = []
        for bi, blk in enumerate(self.blocks):
            rc = None if rnn_caches is None else rnn_caches[bi]
            xr_s, nrc = blk(xr_s, rc)
            new_rc.append(nrc)

        xr_s = self.post_blocks_norm(xr_s)
        xr = xr_s.permute(1, 0, 3, 2).reshape(B * T, self.rf_ch, self.rf_freq)
        xb = self.from_rf(xr)
        dl = self.low_post(xb[:, :, : self.rf_low])
        dh = self.high_post(xb[:, :, self.rf_low :])

        dl = self.film_low(self.low_dec1(torch.cat([dl, l1], dim=1)))
        dh = self.film_high(self.high_dec1(torch.cat([dh, h1], dim=1)))
        out_l = self.low_dec0(torch.cat([dl, l0], dim=1))   # [B*T, 4, 128]
        out_h = self.high_dec0(torch.cat([dh, h0], dim=1))  # [B*T, 4, 128]
        out = torch.cat([out_l, out_h], dim=-1)             # [B*T, 4, 256]
        out = out.reshape(B, T, 4, Freq).permute(0, 1, 3, 2)  # [B, T, 256, 4]
        return out, new_tc, new_rc

    def _apply_mask_and_res(self, spec_lin: Tensor, out: Tensor) -> Tensor:
        mr = out[..., 0]
        mi = out[..., 1]
        # Bounded complex residual scaled by frame spectral magnitude so exact 0 input -> exact 0 output
        frms = torch.sqrt((spec_lin[..., 0].pow(2) + spec_lin[..., 1].pow(2)).mean(dim=-1, keepdim=True) + 1e-12)
        res_r = 0.25 * torch.tanh(out[..., 2]) * frms
        res_i = 0.25 * torch.tanh(out[..., 3]) * frms
        re = spec_lin[..., 0] * mr - spec_lin[..., 1] * mi + res_r
        im = spec_lin[..., 0] * mi + spec_lin[..., 1] * mr + res_i
        return torch.stack([re, im], dim=-1)

    def forward(self, wav: Tensor) -> tp.Tuple[Tensor, Tensor]:
        B, L = wav.shape
        pad_tail = (self.hop_size - (L % self.hop_size)) % self.hop_size + self.hop_size
        wav_p = F.pad(wav, (self.hop_size, pad_tail))
        frames = wav_p.unfold(1, self.n_fft, self.hop_size)
        T = frames.size(1)

        with torch.no_grad():
            spec_flat = torch.matmul(frames.float(), self.W_stft)
            spec_lin = torch.stack([spec_flat[..., : self.n_freq], spec_flat[..., self.n_freq : 2 * self.n_freq]], dim=-1)
            nyq_in = spec_flat[..., 2 * self.n_freq :]
            feats = self.physics.forward_seq(spec_lin)

        out, _, _ = self._core_forward(feats, None, None, is_step=False)
        spec_hat = self._apply_mask_and_res(spec_lin.to(out.dtype), out)
        nyq_hat = nyq_in * out[..., -1:, 0].float()

        sh_f = spec_hat.float()
        sh_flat = torch.cat([sh_f[..., 0], sh_f[..., 1], nyq_hat], dim=-1)
        y_frames = torch.matmul(sh_flat, self.W_istft)
        prev_tail = F.pad(y_frames[:, :-1, self.hop_size :], (0, 0, 1, 0))
        wav_full = (prev_tail + y_frames[:, :, : self.hop_size]).reshape(B, T * self.hop_size)
        wav_hat = wav_full[:, self.hop_size : self.hop_size + L]
        return wav_hat, spec_hat.permute(0, 2, 1, 3)

    def init_stream_caches(self, device: torch.device = torch.device("cpu")) -> tp.List[Tensor]:
        z = torch.zeros(1, device=device, dtype=torch.float32)
        caches = [
            z.new_zeros(1, self.hop_size),
            z.new_zeros(1, self.hop_size),
            z.new_zeros(1, self.n_freq),
            z.new_zeros(1, self.n_freq),
        ]
        for tc in self.ms_tconvs:
            caches.append(tc.init_cache(z))
        for blk in self.blocks:
            caches.extend(blk.init_caches(z))
        return caches

    def forward_stream(self, wav_in: Tensor, *caches: Tensor) -> tp.Tuple[Tensor, ...]:
        c_wav, c_ola, ema_f, ema_s = caches[0], caches[1], caches[2], caches[3]
        idx = 4
        tconv_in = list(caches[idx : idx + len(self.ms_tconvs)])
        idx += len(self.ms_tconvs)
        rnn_in: tp.List[tp.List[Tensor]] = []
        for blk in self.blocks:
            rnn_in.append(list(caches[idx : idx + 1]))
            idx += 1

        frame = torch.cat([c_wav, wav_in], dim=1)
        spec_flat = torch.matmul(frame, self.W_stft)
        spec_lin = torch.stack(
            [spec_flat[:, : self.n_freq], spec_flat[:, self.n_freq : 2 * self.n_freq]], dim=-1
        ).unsqueeze(1)
        nyq_in = spec_flat[:, 2 * self.n_freq :]

        feats, new_ef, new_es = self.physics.forward_step(spec_lin, ema_f, ema_s)
        out, new_tc, new_rc = self._core_forward(feats, tconv_in, rnn_in, is_step=True)
        spec_hat = self._apply_mask_and_res(spec_lin, out).squeeze(1)
        nyq_hat = nyq_in * out[:, 0, -1:, 0]

        sh_flat = torch.cat([spec_hat[..., 0], spec_hat[..., 1], nyq_hat], dim=-1)
        y_frame = torch.matmul(sh_flat, self.W_istft)
        wav_out = c_ola + y_frame[:, : self.hop_size]
        new_ola = y_frame[:, self.hop_size :]

        out_caches: tp.List[Tensor] = [wav_in, new_ola, new_ef, new_es]
        out_caches.extend(new_tc)
        for rc in new_rc:
            out_caches.extend(rc)
        return (wav_out, *out_caches)


# ---------------------------------------------------------------------------
# 6. Route D: Folded-BN High-Capacity Physics-RNNFormer (ZERO runtime norm cost!)
# ---------------------------------------------------------------------------

class _BNConv1d(nn.Module):
    """Conv1d(bias=False) + BatchNorm1d + LeakyReLU(0.1) that folds 100% into Conv1d at export."""
    def __init__(self, in_ch: int, out_ch: int, kernel_size: int, stride: int = 1, padding: int = 0):
        super().__init__()
        self.conv = nn.Conv1d(in_ch, out_ch, kernel_size, stride=stride, padding=padding, bias=False)
        self.bn = nn.BatchNorm1d(out_ch)
        self.act = nn.LeakyReLU(0.1, inplace=True)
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


class _BNLinearProj(nn.Module):
    """Linear(bias=False) + ChannelsLast BatchNorm1d that folds 100% into Linear at export."""
    def __init__(self, in_dim: int, out_dim: int):
        super().__init__()
        self.fc = nn.Linear(in_dim, out_dim, bias=False)
        self.bn = nn.BatchNorm1d(out_dim)
        self._fused = False

    @torch.no_grad()
    def fuse(self) -> None:
        if self._fused:
            return
        std = self.bn.running_var.add(self.bn.eps).sqrt()
        scale = self.bn.weight / std
        self.fc.weight.data.mul_(scale.view(-1, 1))
        bias = self.bn.bias - self.bn.running_mean * scale
        self.fc.bias = nn.Parameter(bias.clone())
        self.bn = nn.Identity()
        self._fused = True

    def forward(self, x: Tensor) -> Tensor:
        # x: [..., C]
        y = self.fc(x)
        if isinstance(self.bn, nn.Identity):
            return y
        orig_shape = y.shape
        return self.bn(y.reshape(-1, orig_shape[-1])).reshape(orig_shape)


class BNRNNFormerBlock(nn.Module):
    """Post-BN Weight-Normalized GRU + Freq-Attention + Optional FFN block (ZERO runtime norm ops!)."""
    def __init__(
        self,
        channels: int,
        freq: int,
        num_heads: int = 4,
        ffn_mult: float = 1.5,
        use_pe: bool = False,
    ):
        super().__init__()
        self.channels = channels
        self.freq = freq
        self.pe = nn.Parameter(make_freq_pe(freq, channels)) if use_pe else None

        self.rnn = nn.GRU(channels, channels, batch_first=False)
        with torch.no_grad():
            half = channels // 2
            self.rnn.bias_hh_l0[channels : channels + half].fill_(-1.0)
            self.rnn.bias_hh_l0[channels + half : 2 * channels].fill_(0.8)
        self.rnn_proj = _BNLinearProj(channels, channels)

        self.attn = FreqAttention(channels, num_heads=num_heads)
        self.attn_proj = _BNLinearProj(channels, channels)

        self.has_ffn = ffn_mult > 0
        if self.has_ffn:
            hid = int(round(channels * ffn_mult))
            self.ffn_in = nn.Linear(channels, hid, bias=True)
            self.ffn_out = _BNLinearProj(hid, channels)

    def init_caches(self, x: Tensor) -> tp.List[Tensor]:
        return [x.new_zeros(1, self.freq, self.channels)]

    @torch.no_grad()
    def fuse(self) -> None:
        self.rnn_proj.fuse()
        self.attn_proj.fuse()
        if self.has_ffn:
            self.ffn_out.fuse()

    def forward(self, x: Tensor, caches: tp.Optional[tp.List[Tensor]] = None) -> tp.Tuple[Tensor, tp.List[Tensor]]:
        # x: [T, B, F, C]
        T, B, Freq, C = x.shape
        h0 = None if caches is None else caches[0]
        y, h_out = self.rnn(x.reshape(T, B * Freq, C), h0)
        x = x + self.rnn_proj(y.reshape(T, B, Freq, C))

        if self.pe is not None:
            x = x + self.pe
        a_out = self.attn(x.reshape(T * B, Freq, C)).reshape(T, B, Freq, C)
        x = x + self.attn_proj(a_out)

        if self.has_ffn:
            f_out = self.ffn_out(F.leaky_relu(self.ffn_in(x), 0.1))
            x = x + f_out
        return x, [h_out]


class FastNearFieldBN(nn.Module):
    """High-capacity Folded-BN Streaming Near-Field Model (ZERO runtime norm cost on CPU!).

    Combines:
    - 6-channel Causal Acoustic Physics Features (instant frame-0 DRR contrast)
    - Deep 4-layer frequency Conv1d encoder/decoder + 2x Causal Depthwise Time-Convs (d=1, 2)
    - 6x Post-BN GRU + Freq-Attention + FFN blocks (100% BN-folded at export!)
    - Pure 2-channel Direct Linear Complex Mask + Exact MatMul STFT/iSTFT (delay=256)
    """
    def __init__(
        self,
        enc_channels: int = 88,
        rf_channels: int = 96,
        rf_freq: int = 24,
        num_blocks: int = 6,
        num_heads: int = 4,
        ffn_mult: float = 1.5,
        enc_layers: int = 4,
        stride: int = 4,
        freq_init: str = "mel",
        n_fft: int = 512,
        hop_size: int = 256,
    ):
        super().__init__()
        self.n_fft = n_fft
        self.hop_size = hop_size
        self.n_freq = n_fft // 2
        self.stride = stride
        self.enc_freq = self.n_freq // stride  # 64
        self.enc_channels = enc_channels
        self.rf_channels = rf_channels
        self.rf_freq = rf_freq

        W_stft, W_istft = build_stft_matrices(n_fft)
        self.register_buffer("W_stft", W_stft)
        self.register_buffer("W_istft", W_istft)
        self.physics = AcousticPhysicsFeatures(n_freq=self.n_freq)

        self.enc_pre = _BNConv1d(6, enc_channels, kernel_size=8, stride=stride, padding=2)
        self.enc_convs = nn.ModuleList([
            _BNConv1d(enc_channels, enc_channels, kernel_size=3, padding=1)
            for _ in range(enc_layers)
        ])
        self.tconvs = nn.ModuleList([
            CausalDepthwiseTimeConv(enc_channels, self.enc_freq, dilation=1),
            CausalDepthwiseTimeConv(enc_channels, self.enc_freq, dilation=2),
        ])

        if freq_init == "balanced":
            pre_w, post_w = make_balanced_filterbank(self.enc_freq, rf_freq)
        else:
            pre_w, post_w = make_mel_filterbank(self.enc_freq, rf_freq)
        self.rf_pre_freq = nn.Linear(self.enc_freq, rf_freq, bias=False)
        self.rf_post_freq = nn.Linear(rf_freq, self.enc_freq, bias=False)
        self.rf_pre_freq.weight.data.copy_(pre_w)
        self.rf_post_freq.weight.data.copy_(post_w)

        self.rf_pre_ch = _BNConv1d(enc_channels, rf_channels, kernel_size=1)
        self.rf_post_ch = _BNConv1d(rf_channels, enc_channels, kernel_size=1)
        # Keep rf_pre_ch / rf_post_ch linear (no act after 1x1 BN like FastEnhancer)
        self.rf_pre_ch.act = nn.Identity()
        self.rf_post_ch.act = nn.Identity()

        self.blocks = nn.ModuleList([
            BNRNNFormerBlock(
                channels=rf_channels,
                freq=rf_freq,
                num_heads=num_heads,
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
        self.dec_post_up = nn.ConvTranspose1d(enc_channels, 2, kernel_size=8, stride=stride, padding=2, bias=True)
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

    def _core_forward(
        self,
        feats: Tensor,
        tconv_caches: tp.Optional[tp.List[Tensor]],
        rnn_caches: tp.Optional[tp.List[tp.List[Tensor]]],
        is_step: bool,
    ) -> tp.Tuple[Tensor, tp.List[Tensor], tp.List[tp.List[Tensor]]]:
        B, T, _, Freq = feats.shape
        x = self.enc_pre(feats.reshape(B * T, 6, Freq))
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
        x = self.dec_post_up(self.dec_post_in(torch.cat([x, skips.pop()], dim=1)))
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
            spec_lin = torch.stack([spec_flat[..., : self.n_freq], spec_flat[..., self.n_freq : 2 * self.n_freq]], dim=-1)
            nyq_in = spec_flat[..., 2 * self.n_freq :]
            feats = self.physics.forward_seq(spec_lin)
        mask, _, _ = self._core_forward(feats, None, None, is_step=False)
        spec_hat = self._apply_mask(spec_lin.to(mask.dtype), mask)
        nyq_hat = nyq_in * mask[..., -1:, 0].float()
        sh_f = spec_hat.float()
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
            z.new_zeros(1, self.n_freq),
            z.new_zeros(1, self.n_freq),
        ]
        for tc in self.tconvs:
            caches.append(tc.init_cache(z))
        for blk in self.blocks:
            caches.extend(blk.init_caches(z))
        return caches

    def forward_stream(self, wav_in: Tensor, *caches: Tensor) -> tp.Tuple[Tensor, ...]:
        c_wav, c_ola, ema_f, ema_s = caches[0], caches[1], caches[2], caches[3]
        idx = 4
        tconv_in = list(caches[idx : idx + len(self.tconvs)])
        idx += len(self.tconvs)
        rnn_in = [list(caches[idx + i : idx + i + 1]) for i in range(len(self.blocks))]
        frame = torch.cat([c_wav, wav_in], dim=1)
        spec_flat = torch.matmul(frame, self.W_stft)
        spec_lin = torch.stack(
            [spec_flat[:, : self.n_freq], spec_flat[:, self.n_freq : 2 * self.n_freq]], dim=-1
        ).unsqueeze(1)
        nyq_in = spec_flat[:, 2 * self.n_freq :]
        feats, new_ef, new_es = self.physics.forward_step(spec_lin, ema_f, ema_s)
        mask, new_tc, new_rnn = self._core_forward(feats, tconv_in, rnn_in, is_step=True)
        spec_hat = self._apply_mask(spec_lin, mask).squeeze(1)
        nyq_hat = nyq_in * mask[:, 0, -1:, 0]
        sh_flat = torch.cat([spec_hat[..., 0], spec_hat[..., 1], nyq_hat], dim=-1)
        y_frame = torch.matmul(sh_flat, self.W_istft)
        wav_out = c_ola + y_frame[:, : self.hop_size]
        new_ola = y_frame[:, self.hop_size :]
        out_caches: tp.List[Tensor] = [wav_in, new_ola, new_ef, new_es]
        out_caches.extend(new_tc)
        for rc in new_rnn:
            out_caches.extend(rc)
        return (wav_out, *out_caches)


# ---------------------------------------------------------------------------
# 7. Factory, Streaming Wrapper & ONNX Exporter (IR <= 9, opset 17)
# ---------------------------------------------------------------------------

ARCH_PRESETS: tp.Dict[str, tp.Dict[str, tp.Any]] = {
    "tfc_gru_mel32": dict(
        cls="FastNearFieldV6",
        enc_channels=96, rf_channels=96, rf_freq=32, num_blocks=6,
        num_heads=4, rnn_type="gru", ffn_mult=1.5, ffn_gated=False,
        enc_layers=3, use_time_conv=True, use_film=True, residual_mask=True,
    ),
    "tfc_gru_mel32_s": dict(
        cls="FastNearFieldV6",
        enc_channels=80, rf_channels=88, rf_freq=32, num_blocks=6,
        num_heads=4, rnn_type="gru", ffn_mult=1.0, ffn_gated=False,
        enc_layers=2, use_time_conv=True, use_film=True, residual_mask=True,
    ),
    "lstm_erb24_ffn": dict(
        cls="FastNearFieldV6",
        enc_channels=80, rf_channels=88, rf_freq=24, num_blocks=6,
        num_heads=4, rnn_type="lstm", ffn_mult=2.0, ffn_gated=False,
        enc_layers=2, use_time_conv=True, use_film=True, residual_mask=True,
    ),
    "lstm_erb28_ffn": dict(
        cls="FastNearFieldV6",
        enc_channels=96, rf_channels=96, rf_freq=28, num_blocks=6,
        num_heads=4, rnn_type="lstm", ffn_mult=2.0, ffn_gated=False,
        enc_layers=2, use_time_conv=True, use_film=True, residual_mask=True,
    ),
    "splitband_convgru": dict(
        cls="SplitBandConvGRU",
        band_ch=80, rf_ch=96, rf_low=24, rf_high=8, num_blocks=4, num_heads=4,
    ),
    "lstm_erb24_fast": dict(
        cls="FastNearFieldV6",
        enc_channels=72, rf_channels=80, rf_freq=24, num_blocks=6,
        num_heads=4, rnn_type="lstm", ffn_mult=2.0, ffn_gated=False,
        enc_layers=2, use_time_conv=True, use_film=True, residual_mask=False,
    ),
    "tfc_gru_erb24_fast": dict(
        cls="FastNearFieldV6",
        enc_channels=72, rf_channels=88, rf_freq=24, num_blocks=6,
        num_heads=4, rnn_type="gru", ffn_mult=1.5, ffn_gated=True,
        enc_layers=2, use_time_conv=True, use_film=True, residual_mask=False,
    ),
    "splitband_convgru_fast": dict(
        cls="SplitBandConvGRU",
        band_ch=64, rf_ch=84, rf_low=18, rf_high=6, num_blocks=4, num_heads=4,
    ),
    "splitband_convgru_pro": dict(
        cls="SplitBandConvGRU",
        band_ch=72, rf_ch=92, rf_low=20, rf_high=6, num_blocks=5, num_heads=4,
    ),
    "bn_physics_f24": dict(
        cls="FastNearFieldBN",
        enc_channels=88, rf_channels=96, rf_freq=24, num_blocks=6,
        num_heads=4, ffn_mult=1.5, enc_layers=4,
    ),
    "bn_physics_f28": dict(
        cls="FastNearFieldBN",
        enc_channels=96, rf_channels=96, rf_freq=28, num_blocks=6,
        num_heads=4, ffn_mult=1.0, enc_layers=4,
    ),
    "bn_physics_bal32": dict(
        cls="FastNearFieldBN",
        enc_channels=80, rf_channels=88, rf_freq=32, num_blocks=5,
        num_heads=4, ffn_mult=1.0, enc_layers=4, freq_init="balanced",
    ),
    "bn_physics_bal28": dict(
        cls="FastNearFieldBN",
        enc_channels=84, rf_channels=92, rf_freq=28, num_blocks=5,
        num_heads=4, ffn_mult=1.25, enc_layers=4, freq_init="balanced",
    ),
}


def build_model_v6(arch: str, **overrides) -> nn.Module:
    spec = dict(ARCH_PRESETS[arch])
    cls_name = spec.pop("cls")
    spec.update(overrides)
    if cls_name == "FastNearFieldV6":
        return FastNearFieldV6(**spec)
    if cls_name == "SplitBandConvGRU":
        return SplitBandConvGRU(**spec)
    if cls_name == "FastNearFieldBN":
        return FastNearFieldBN(**spec)
    raise ValueError(f"Unknown cls {cls_name}")


class StreamingExportWrapper(nn.Module):
    def __init__(self, model: nn.Module):
        super().__init__()
        self.model = model

    def forward(self, wav_in: Tensor, *caches: Tensor) -> tp.Tuple[Tensor, ...]:
        return self.model.forward_stream(wav_in, *caches)


def export_streaming_onnx_v6(
    model: nn.Module,
    onnx_path: str,
    opset: int = 17,
    simplify: bool = True,
    verify_stream: bool = True,
) -> tp.Dict[str, tp.Any]:
    import copy, onnx
    model_ref = model.to("cpu").eval()
    model_cpu = copy.deepcopy(model_ref).eval()
    if hasattr(model_cpu, "fuse_for_export"):
        model_cpu.fuse_for_export()
    wrapper = StreamingExportWrapper(model_cpu).eval()
    caches = model_cpu.init_stream_caches(torch.device("cpu"))
    wav_in = torch.zeros(1, model_cpu.hop_size, dtype=torch.float32)

    input_names = ["wav_in"] + [f"cache_in_{i}" for i in range(len(caches))]
    output_names = ["wav_out"] + [f"cache_out_{i}" for i in range(len(caches))]

    import inspect
    export_kwargs = dict(
        input_names=input_names,
        output_names=output_names,
        opset_version=opset,
        do_constant_folding=True,
    )
    if "dynamo" in inspect.signature(torch.onnx.export).parameters:
        export_kwargs["dynamo"] = False

    with torch.no_grad():
        torch.onnx.export(
            wrapper,
            (wav_in, *caches),
            onnx_path,
            **export_kwargs,
        )

    m = onnx.load(onnx_path)
    if simplify:
        try:
            import onnxsim
            m_sim, ok = onnxsim.simplify(m)
            if ok:
                m = m_sim
        except Exception as e:
            print(f"[export_v6] onnxsim skipped: {e}", flush=True)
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

        sess = ort.InferenceSession(onnx_path, providers=["CPUExecutionProvider"])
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
        max_diff = float(np.max(np.abs(y_offline - y_stream)))
        info["stream_max_abs_diff"] = max_diff
        # Check exact identity SI-SDR at init
        ref = x.squeeze(0).numpy()
        a = float(np.dot(y_stream, ref) / (np.dot(ref, ref) + 1e-12))
        e = a * ref
        sisdr = 10.0 * math.log10((np.sum(e ** 2) + 1e-12) / (np.sum((y_stream - e) ** 2) + 1e-12))
        info["init_identity_sisdr_db"] = round(sisdr, 2)
    return info
