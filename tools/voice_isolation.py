# -*- coding: utf-8 -*-
"""Target-speaker extraction for the realtime engine, using local ONNX models.

Streaming overlap-add and sample selection ported from VoxLock (Apache-2.0):
https://github.com/arbazsiddiqui/voxlock (voxlock/core.py).
Adapted for RVC Fabric: CPU sessions, enrollment warm-up and fixed-size blocks.
Model revision: 2413b292bc2c337bfc19a9802aaf3e011e68e9c4, onnx/v2.
Speaker verification uses 3D-Speaker CAM++ (Apache-2.0):
https://github.com/modelscope/3D-Speaker, ONNX export by sherpa-onnx.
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
GATE_WINDOW_SECONDS = 1.0
GATE_THRESHOLD = 0.5
GATE_HOLD_SECONDS = 0.5
GATE_MIN_VOICED_SECONDS = 0.3
GATE_ENERGY_DB = -45.0
GATE_FRAME_SAMPLES = SR // 100
_LOG = logging.getLogger(__name__)


def sample_path() -> Path:
    """Resolve the same current/legacy user directory as the Rust shell."""
    current, legacy = ROOT / "User_Data", ROOT / "UserData"
    data = current if current.is_dir() or not legacy.is_dir() else legacy
    return data / "voice_isolation" / "sample.wav"


def models_ready() -> bool:
    return all(
        (MODEL_DIR / name).is_file()
        for name in ("enroll.onnx", "chunk_int8.onnx", "speaker.onnx")
    )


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


def load_sample(path, *, full=False) -> np.ndarray:
    """Read 16 kHz mono audio; preserve the full recording for speaker enrollment."""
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
    selected = fit_sample(audio)
    return np.ascontiguousarray(audio, dtype=np.float32) if full else selected


@lru_cache(maxsize=3)
def _session(path):
    """All three local models share the same CPU loading options and cache."""
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(
        path, options, providers=["CPUExecutionProvider"]
    )


def _sessions(model_dir):
    """Keep VoxLock weights resident; recurrent state belongs to each stream."""
    return tuple(_session(str(Path(model_dir) / name)) for name in ("enroll.onnx", "chunk_int8.onnx"))


class SpeakerGate:
    """Confirm the speaker from VoxLock output, then input when needed.

    Registration uses the entire recording. Streaming decisions use at most
    one second, and hold time follows sample counts rather than callback count.
    """

    def __init__(self, sample_16k):
        self.session = _session(str(MODEL_DIR / "speaker.onnx"))
        self.reference = self._embedding(sample_16k)
        self.reset()

    def _embedding(self, audio):
        import torch
        from torchaudio.compliance.kaldi import fbank

        wave = torch.from_numpy(np.ascontiguousarray(audio, dtype=np.float32))
        features = fbank(
            wave[None], num_mel_bins=80, sample_frequency=SR, dither=0.0,
        )
        features = (features - features.mean(0, keepdim=True)).numpy()[None]
        embedding = self.session.run(["embedding"], {"x": features})[0][0]
        norm = np.linalg.norm(embedding)
        if not np.isfinite(norm) or norm <= 0:
            raise ValueError("invalid speaker embedding")
        return embedding / norm

    @staticmethod
    def _voiced(audio):
        n = len(audio) // GATE_FRAME_SAMPLES
        frames = audio[:n * GATE_FRAME_SAMPLES].reshape(n, GATE_FRAME_SAMPLES)
        energy_db = 10 * np.log10(np.mean(frames ** 2, axis=1) + 1e-12)
        return frames[energy_db > GATE_ENERGY_DB].reshape(-1)

    def reset(self):
        """Clear history and hold without repeating speaker registration."""
        self._buffer = np.zeros(0, dtype=np.float32)
        self._input_buffer = np.zeros(0, dtype=np.float32)
        self._samples = 0
        self._last_match = None
        self.similarity = None

    def feed(self, y16, x16=None) -> bool:
        y16 = np.asarray(y16, dtype=np.float32)
        self._samples += len(y16)
        self._buffer = np.concatenate([self._buffer, y16])[-int(GATE_WINDOW_SECONDS * SR):]
        if x16 is not None:
            x16 = np.asarray(x16, dtype=np.float32)
            self._input_buffer = np.concatenate([self._input_buffer, x16])[-int(GATE_WINDOW_SECONDS * SR):]
        self.similarity = None
        # A silent block still ages the window/hold, but must not reconfirm an
        # old voice left in the window and extend the hold through a pause.
        if self._voiced(y16).size:
            voiced = self._voiced(self._buffer)
            if len(voiced) >= round(GATE_MIN_VOICED_SECONDS * SR):
                self.similarity = float(self._embedding(voiced) @ self.reference)
        if (
            (self.similarity is None or self.similarity < GATE_THRESHOLD)
            and x16 is not None and self._voiced(x16).size
        ):
            voiced = self._voiced(self._input_buffer)
            if len(voiced) >= round(GATE_MIN_VOICED_SECONDS * SR):
                similarity = float(self._embedding(voiced) @ self.reference)
                self.similarity = similarity if self.similarity is None else max(self.similarity, similarity)
        if self.similarity is not None and self.similarity >= GATE_THRESHOLD:
            self._last_match = self._samples
        return (
            self._last_match is not None
            and self._samples - self._last_match <= round(GATE_HOLD_SECONDS * SR)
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

    def __init__(self, isolator, gate=None):
        self.isolator = isolator
        self.gate = gate
        self._clear()

    def _clear(self):
        self.fifo = np.zeros(DELAY, dtype=np.float32)
        self.underruns = 0
        self.underrun_samples = 0
        self.failed = False

    def reset(self):
        self.isolator.reset()
        if self.gate is not None:
            self.gate.reset()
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
            if self.gate is not None and not self.gate.feed(silent, x16):
                silent.fill(0)
            return silent
        except Exception:
            self.failed = True
            self.fifo = np.zeros(0, dtype=np.float32)
            _LOG.exception("Voice isolation failed; muting until the stream is reset")
            return np.zeros(n, dtype=np.float32)
