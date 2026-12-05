# -*- coding: utf-8 -*-
"""Near-field speech isolation for the realtime engine, using a local ONNX model.

Streaming 16 kHz inference with hop=256 (16 ms) and model delay=256 samples.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = ROOT / "assets" / "voice_isolation"
MODEL_FILE = "nearfield_v5.onnx"
SR = 16000
HOP = 256
DELAY = 256
_LOG = logging.getLogger(__name__)


def model_path() -> Path:
    return MODEL_DIR / MODEL_FILE


def models_ready() -> bool:
    return model_path().is_file()


@lru_cache(maxsize=2)
def _session(path: str):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(
        path, options, providers=["CPUExecutionProvider"]
    )


class Isolator:
    """Streaming near-field speech separator (16 kHz, 256-sample hop)."""

    def __init__(self, session=None):
        self.session = _session(str(model_path())) if session is None else session
        self._cache_specs = [
            (item.name, tuple(item.shape), item.name.replace("_in", "_out"))
            for item in self.session.get_inputs()
            if item.name.startswith("cache")
        ]
        self._outs = [item.name for item in self.session.get_outputs()]
        self.reset()

    def reset(self):
        """Reset recurrent model caches and residual input buffer."""
        self.cache = {
            name: np.zeros(shape, dtype=np.float32)
            for name, shape, _ in self._cache_specs
        }
        self._buf = np.zeros(0, dtype=np.float32)

    def push(self, x16: np.ndarray) -> np.ndarray:
        chunk = np.asarray(x16, dtype=np.float32).reshape(-1)
        if chunk.size:
            self._buf = np.concatenate([self._buf, chunk]) if self._buf.size else chunk
        count = len(self._buf) // HOP
        if count <= 0:
            return np.zeros(0, dtype=np.float32)
        out = []
        buf = self._buf
        for i in range(count):
            feed = dict(self.cache)
            feed["wav_in"] = buf[i * HOP:(i + 1) * HOP][None]
            res = dict(zip(self._outs, self.session.run(self._outs, feed)))
            out.append(res["wav_out"].reshape(-1))
            for name, _, out_name in self._cache_specs:
                self.cache[name] = res[out_name]
        self._buf = buf[count * HOP:].copy()
        return np.concatenate(out).astype(np.float32, copy=False)


class BlockFeeder:
    """Convert 256-sample streaming frames to arbitrary fixed blocks.

    Pre-fills one hop (256 samples) in the FIFO so non-aligned block sizes
    never underrun. A failed stream stays silent until reset.
    """

    DELAY = DELAY

    def __init__(self, isolator):
        self.isolator = isolator
        self._clear()

    def _clear(self):
        self.fifo = np.zeros(DELAY, dtype=np.float32)
        self.underruns = 0
        self.underrun_samples = 0
        self.failed = False

    def reset(self):
        self.isolator.reset()
        self._clear()

    def feed(self, x16: np.ndarray) -> np.ndarray:
        n = len(x16)
        silent = np.zeros(n, dtype=np.float32)
        if self.failed:
            return silent
        try:
            y = np.asarray(self.isolator.push(x16), dtype=np.float32)
            if y.ndim != 1 or not np.isfinite(y).all():
                raise ValueError("invalid voice isolation output")
            self.fifo = np.concatenate([self.fifo, y])
            take = min(n, len(self.fifo))
            silent[:take] = self.fifo[:take]
            self.fifo = self.fifo[take:]
            if take < n:
                self.underruns += 1
                self.underrun_samples += n - take
            return silent
        except Exception:
            self.failed = True
            self.fifo = np.zeros(0, dtype=np.float32)
            _LOG.exception("Voice isolation failed; muting until the stream is reset")
            return np.zeros(n, dtype=np.float32)
