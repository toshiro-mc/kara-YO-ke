"""Inference for Kimberley Jensen's stereo MelBandRoformer.ckpt with native PyTorch.

The checkpoint uses six time/frequency transformer pairs, 60 overlapping
Slaney mel bands, and one complex stereo vocal mask. See THIRD_PARTY.md.
"""
from pathlib import Path
import math

import torch
from torch import nn
from torch.nn import functional as F
from torchaudio.functional import melscale_fbanks

from .metal import fix_linear_bias

SAMPLE_RATE = 44100
CHUNK = 8 * SAMPLE_RATE
FFT, STEP = 2048, 441
BANDS, DIM, HEADS, HEAD_DIM = 60, 384, 8, 64


class _Norm(nn.Module):
    def __init__(self, width):
        super().__init__()
        self.gamma = nn.Parameter(torch.ones(width))

    def forward(self, x):
        return F.normalize(x, dim=-1) * math.sqrt(x.size(-1)) * self.gamma


class _Rotation(nn.Module):
    def __init__(self):
        super().__init__()
        self.freqs = nn.Parameter(torch.empty(HEAD_DIM // 2), requires_grad=False)

    def forward(self, qk):
        # Rotate adjacent feature pairs by the position-dependent phase.
        pos = torch.arange(qk.size(-2), device=qk.device)
        phase = pos[:, None] * self.freqs
        a, b = qk.unflatten(-1, (-1, 2)).unbind(-1)
        cos, sin = phase.cos().to(qk.dtype), phase.sin().to(qk.dtype)
        return torch.stack((a * cos - b * sin, b * cos + a * sin), dim=-1).flatten(-2)


class _Attention(nn.Module):
    def __init__(self):
        super().__init__()
        self.rotary_embed = _Rotation()
        self.norm = _Norm(DIM)
        self.to_qkv = nn.Linear(DIM, 3 * HEADS * HEAD_DIM, bias=False)
        self.to_gates = nn.Linear(DIM, HEADS)
        self.to_out = nn.Sequential(nn.Linear(HEADS * HEAD_DIM, DIM, bias=False))

    def forward(self, x):
        x = self.norm(x)
        batch, steps, _ = x.shape
        qkv = self.to_qkv(x).view(batch, steps, 3, HEADS, HEAD_DIM)
        q, k, v = qkv.permute(2, 0, 3, 1, 4)
        attended = F.scaled_dot_product_attention(self.rotary_embed(q), self.rotary_embed(k), v)
        gates = self.to_gates(x).sigmoid().unsqueeze(-1)
        return self.to_out((attended.transpose(1, 2) * gates).flatten(2))


class _FeedForward(nn.Module):
    def __init__(self):
        super().__init__()
        self.net = nn.Sequential(
            _Norm(DIM), nn.Linear(DIM, 4 * DIM), nn.GELU(),
            nn.Identity(), nn.Linear(4 * DIM, DIM),
        )


class _Block(nn.Module):
    def __init__(self):
        super().__init__()
        # Keep the nesting and layer numbers of the original state dict.
        self.layers = nn.ModuleList([nn.ModuleList([_Attention(), _FeedForward()])])
        self.norm = _Norm(DIM)

    def forward(self, x):
        attention, ff = self.layers[0]
        x = x + attention(x)
        return self.norm(x + ff.net(x))


class _VocalMask(nn.Module):
    def __init__(self, widths):
        super().__init__()
        self.band_split = nn.Module()
        self.band_split.to_features = nn.ModuleList(
            nn.Sequential(_Norm(n), nn.Linear(n, DIM)) for n in widths
        )
        self.layers = nn.ModuleList(nn.ModuleList([_Block(), _Block()]) for _ in range(6))
        estimator = nn.Module()
        estimator.to_freqs = nn.ModuleList(
            nn.Sequential(nn.Sequential(
                nn.Linear(DIM, 4 * DIM), nn.Tanh(),
                nn.Linear(4 * DIM, 4 * DIM), nn.Tanh(),
                nn.Linear(4 * DIM, 2 * n),
            ), nn.GLU()) for n in widths
        )
        self.mask_estimators = nn.ModuleList([estimator])

    def forward(self, bands):
        x = torch.stack([encoder(band) for encoder, band in
                         zip(self.band_split.to_features, bands)], dim=0)
        for temporal, spectral in self.layers:
            x = spectral(temporal(x).transpose(0, 1)).transpose(0, 1)
        outputs = self.mask_estimators[0].to_freqs
        return torch.cat([decoder(band) for decoder, band in zip(outputs, x)], dim=1)


class VocalSeparator:
    """Map a single stereo window to vocals at exactly the input sample positions."""
    def __init__(self, checkpoint: Path, device: str):
        coverage = melscale_fbanks(FFT // 2 + 1, 0, SAMPLE_RATE / 2, BANDS,
                                   SAMPLE_RATE, mel_scale="slaney").T > 0
        coverage[0, 0] = coverage[-1, -1] = True
        # Each frequency bin contributes real and imaginary values for L and R.
        self.widths = (coverage.sum(1) * 4).tolist()
        self.bins = coverage.nonzero()[:, 1].to(device)
        self.count = coverage.sum(0).to(device)
        self.window = torch.hann_window(FFT, device=device)
        with torch.device("meta"):
            self.model = _VocalMask(self.widths)
        weights = torch.load(checkpoint, weights_only=True, map_location="cpu", mmap=True)
        self.model.load_state_dict(weights, assign=True, strict=True)
        self.model.eval().to(device)
        if device == "mps":
            fix_linear_bias(self.model)

    @torch.inference_mode()
    def __call__(self, audio):
        spec = torch.stft(audio, FFT, STEP, window=self.window, return_complex=True)
        # [time, frequency, channel, real/imag] in each overlapping band.
        packed = torch.view_as_real(spec).permute(2, 1, 0, 3)
        features = packed.index_select(1, self.bins).flatten(1)
        with torch.autocast("cuda", enabled=audio.is_cuda):
            masks = self.model(features.split(self.widths, dim=1))
        # Average the masks where two bands cover the same bin before synthesis.
        masks = masks.float().view(features.size(0), -1, 2, 2)
        combined = torch.zeros_like(packed).index_add_(1, self.bins, masks)
        mask = torch.view_as_complex(combined.contiguous()).permute(2, 1, 0)
        return torch.istft(spec * (mask / self.count[:, None]), FFT, STEP,
                           window=self.window, length=audio.size(-1))
