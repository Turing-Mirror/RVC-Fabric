# -*- coding: utf-8 -*-
"""Target-speaker extraction for the realtime engine, using local ONNX models.

Streaming overlap-add and sample selection ported from VoxLock (Apache-2.0):
https://github.com/arbazsiddiqui/voxlock (voxlock/core.py).
Adapted for RVC Fabric: CPU sessions, enrollment warm-up and fixed-size blocks.
Model revision: 2413b292bc2c337bfc19a9802aaf3e011e68e9c4, onnx/v2.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
MODEL_DIR = ROOT / "assets" / "voice_isolation"
SR, HOP, NFFT, PAD = 16000, 128, 512, 256
SAMPLE = 3 * SR
DELAY = 512
WIN2 = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(NFFT) / NFFT)).astype(np.float32) ** 2
GAIN = -0.5
_LOG = logging.getLogger(__name__)


def sample_path() -> Path:
    """Resolve the same current/legacy user directory as the Rust shell."""
    current, legacy = ROOT / "User_Data", ROOT / "UserData"
    data = current if current.is_dir() or not legacy.is_dir() else legacy
    return data / "voice_isolation" / "sample.wav"


def models_ready() -> bool:
    return all((MODEL_DIR / name).is_file() for name in ("enroll.onnx", "chunk_int8.onnx"))


def loud_sample(mix, sec=3.0, within=30.0) -> np.ndarray:
    """Choose the loudest contiguous window on the model's 10 ms grid."""
    seg = np.asarray(mix, dtype=np.float32)[:int(within * SR)]
    n, width = len(seg) // 160, int(sec * SR / 160)
    if n <= width:
        return seg
    energy = (seg[:n * 160].reshape(n, 160) ** 2).mean(axis=1)
    start = int(np.convolve(energy, np.ones(width), "valid").argmax()) * 160
    return seg[start:start + int(sec * SR)]


def fit_sample(sample) -> np.ndarray:
    """Return exactly three seconds, rejecting short or unusable enrollment."""
    sample = np.asarray(sample, dtype=np.float32)
    if sample.ndim != 1 or not np.isfinite(sample).all():
        raise ValueError("voice sample must be finite mono audio")
    if len(sample) < SAMPLE:
        raise ValueError("voice sample must be at least 3 seconds long")
    return np.ascontiguousarray(loud_sample(sample)[:SAMPLE])


def load_sample(path) -> np.ndarray:
    """Read audio as 16 kHz mono float32 and select the enrollment window."""
    import soundfile as sf

    try:
        audio, sr = sf.read(str(path), dtype="float32", always_2d=True)
        audio = audio.mean(axis=1)
    except (RuntimeError, ValueError):
        # librosa can use the Runtime's existing decoders for other formats.
        import librosa

        audio, sr = librosa.load(str(path), sr=None, mono=True)
    if sr != SR:
        import librosa

        audio = librosa.resample(audio, orig_sr=sr, target_sr=SR)
    return fit_sample(audio)


@lru_cache(maxsize=1)
def _sessions(model_dir):
    """Keep weights resident across toggles; recurrent state belongs to a stream."""
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return tuple(
        ort.InferenceSession(
            str(Path(model_dir) / name), options, providers=["CPUExecutionProvider"]
        )
        for name in ("enroll.onnx", "chunk_int8.onnx")
    )


class _Stream:
    """VoxLock frame alignment, recurrent state and normalized overlap-add."""

    def __init__(self, chunk_session, voice):
        self.chunk = chunk_session
        self.voice = voice
        shapes = {item.name: item.shape for item in self.chunk.get_inputs()}
        self.h = np.zeros(shapes["h"], dtype=np.float32)
        self.c = np.zeros(shapes["c"], dtype=np.float32)
        self._start()

    def _start(self):
        """Reset segment padding/overlap, preserving enrollment and LSTM memory."""
        self.head = np.zeros(0, dtype=np.float32)
        self.buf = None
        self.ola = np.zeros(NFFT, dtype=np.float32)
        self.env = np.zeros(NFFT, dtype=np.float32)
        self.dropped = 0
        self.n_in = self.n_out = 0

    def _run(self, frames_per_run=100):
        out = []
        while self.buf is not None and len(self.buf) >= NFFT:
            count = min(frames_per_run, 1 + (len(self.buf) - NFFT) // HOP)
            segment = self.buf[:(count - 1) * HOP + NFFT]
            frames, self.h, self.c = self.chunk.run(
                ["frames", "h_out", "c_out"],
                {"wav": segment[None], **self.voice, "h": self.h, "c": self.c},
            )
            ola = np.concatenate([self.ola, np.zeros(count * HOP, dtype=np.float32)])
            env = np.concatenate([self.env, np.zeros(count * HOP, dtype=np.float32)])
            for j in range(count):
                ola[j * HOP:j * HOP + NFFT] += frames[0, j]
                env[j * HOP:j * HOP + NFFT] += WIN2
            done = count * HOP
            y = ola[:done] / np.where(env[:done] > 1e-11, env[:done], 1.0)
            self.ola, self.env = ola[done:], env[done:]
            self.buf = self.buf[done:]
            cut = min(self.dropped, len(y))
            self.dropped -= cut
            out.append(y[cut:] * GAIN)
        return np.concatenate(out) if out else np.zeros(0, dtype=np.float32)

    def push(self, chunk):
        chunk = np.asarray(chunk, dtype=np.float32)
        self.n_in += len(chunk)
        if self.buf is None:
            self.head = np.concatenate([self.head, chunk])
            if len(self.head) <= PAD:
                return np.zeros(0, dtype=np.float32)
            self.buf = np.concatenate([self.head[1:PAD + 1][::-1], self.head])
            self.head = np.zeros(0, dtype=np.float32)
            self.dropped = PAD
        else:
            self.buf = np.concatenate([self.buf, chunk])
        y = self._run()
        self.n_out += len(y)
        return y

    def flush(self):
        """Finish one segment, retaining LSTM state for the next push."""
        if self.buf is None:
            self._start()
            return np.zeros(0, dtype=np.float32)
        x = np.concatenate([self.buf, self.buf[-PAD - 1:-1][::-1]])
        nframes = 1 + (len(x) - NFFT) // HOP
        self.buf = np.pad(x, (0, max(0, (nframes - 1) * HOP + NFFT - len(x))))
        y = self._run()
        tail = self.ola / np.where(self.env > 1e-11, self.env, 1.0) * GAIN
        y = np.concatenate([y, tail])[:max(0, self.n_in - self.n_out)]
        self._start()
        return y


class Isolator:
    """A warmed streaming extractor locked to one recorded voice."""

    def __init__(self, sample_16k):
        self.sample = fit_sample(sample_16k).copy()
        enroll, self.chunk = _sessions(str(MODEL_DIR))
        self.voice = dict(zip(
            ("enroll_n", "k", "v"),
            enroll.run(["enroll_n", "k", "v"], {"enroll": self.sample[None]}),
        ))
        self.reset()

    def reset(self):
        """Recreate and warm the stream off the audio thread."""
        stream = _Stream(self.chunk, self.voice)
        stream.push(self.sample)
        stream.push(np.zeros(SR // 5, dtype=np.float32))
        stream.flush()
        self.stream = stream

    def push(self, x16: np.ndarray) -> np.ndarray:
        return self.stream.push(x16)


class BlockFeeder:
    """Convert variable frame output to fixed blocks with 512 samples of delay.

    A failed stream stays silent until reset; never substitute microphone audio.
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
