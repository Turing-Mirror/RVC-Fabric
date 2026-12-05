"""Colab mirror of locked dbon_eval.py + dbon_eval2.py (for running locked checks on Colab only)."""
from __future__ import annotations

import glob
import os
import sys
import time

import librosa
import numpy as np
import onnxruntime as ort
import soundfile as sf
from scipy.signal import fftconvolve

SR = 16000


def eval_locked(onnx_path: str, ref_dir: str = "/content/eval_ref") -> None:
    print(f"\n================ LOCKED EVAL (COLAB): {os.path.basename(onnx_path)} ================")
    # --- Part 1: exact dbon_eval.py logic ---
    mix, sr = sf.read(f"{ref_dir}/timeline_14seg.wav", dtype="float32")
    assert sr == SR
    s = ort.InferenceSession(onnx_path, providers=["CPUExecutionProvider"])
    ins = {i.name: i for i in s.get_inputs()}
    cache = {n: np.zeros(i.shape, np.float32) for n, i in ins.items() if n.startswith("cache")}
    outs = [o.name for o in s.get_outputs()]
    y = []
    t0 = time.perf_counter()
    n = len(mix) // 256
    for k in range(n):
        feed = dict(cache)
        feed["wav_in"] = mix[k * 256 : (k + 1) * 256][None]
        r = dict(zip(outs, s.run(outs, feed)))
        y.append(r["wav_out"].reshape(-1))
        for c in cache:
            cache[c] = r[c.replace("_in", "_out")]
    dt = time.perf_counter() - t0
    y = np.concatenate(y)
    print(f"[dbon_eval] per-frame ms {dt/n*1000:.3f} (Colab CPU) | out len {len(y)}")
    a = mix[: SR * 5]
    b = y[: SR * 5]
    best = max(range(0, 1024), key=lambda L: float(np.dot(a[: len(a) - L], b[L:])))
    print(f"[dbon_eval] delay samples {best}")
    segs = [
        ("me", 5), ("gap", 3), ("tsukuyomi room", 5), ("gap", 3), ("ayaka room", 5),
        ("gap", 3), ("tsukuyomi dry", 5), ("gap", 3), ("both (ts room)", 5), ("gap", 2),
        ("me again", 5), ("ts right after me", 4), ("gap", 1), ("me other tone", 4),
    ]
    db = lambda v: 10 * np.log10((v ** 2).mean() + 1e-12)
    pos = 0
    y2 = y[best:]
    for name, sec in segs:
        m = int(sec * SR)
        if name != "gap":
            seg_db = db(y2[pos : pos + m]) - db(mix[pos : pos + m])
            extra = ""
            if name in ("tsukuyomi room", "ts right after me"):
                s0 = db(y2[pos : pos + SR // 2]) - db(mix[pos : pos + SR // 2])
                s1 = db(y2[pos : pos + SR]) - db(mix[pos : pos + SR])
                extra = f"  (0.5s: {s0:+6.1f}, 1.0s: {s1:+6.1f})"
            print(f"  {name:18s} {seg_db:+6.1f} dB{extra}")
        pos += m

    # --- Part 2: exact dbon_eval2.py logic ---
    me_files = sorted(glob.glob(f"{ref_dir}/me/*.wav"))
    ts_files = sorted(glob.glob(f"{ref_dir}/ts/*.wav"))
    if not me_files or not ts_files:
        print("[dbon_eval2] skipped (me/ts wav slices not unpacked)")
        return

    def load(p):
        a, r = sf.read(p, dtype="float32", always_2d=True)
        a = librosa.resample(a.mean(1), orig_sr=r, target_sr=SR)
        return a / (np.abs(a).max() + 1e-9) * 0.5

    def take(files, sec):
        out = np.concatenate([np.concatenate([load(f), np.zeros(SR // 7, np.float32)]) for f in files])
        return out[: int(sec * SR)]

    rng = np.random.default_rng(1)

    def ir(rt, drr_db):
        t = np.arange(int(SR * rt * 1.2)) / SR
        h = rng.standard_normal(len(t)).astype(np.float32) * np.exp(-6.9 * t / rt).astype(np.float32)
        h[:16] = 0
        h *= 10 ** (-drr_db / 20) / np.sqrt((h ** 2).sum())
        h[0] = 1
        return h

    room = lambda x, h: fftconvolve(x, h)[: len(x)].astype(np.float32)

    def run_wav(x):
        c_state = {i.name: np.zeros(i.shape, np.float32) for i in s.get_inputs() if i.name.startswith("cache")}
        ys = []
        xp = np.concatenate([x, np.zeros(512, np.float32)])
        for k in range(len(xp) // 256):
            f = dict(c_state)
            f["wav_in"] = xp[k * 256 : (k + 1) * 256][None]
            r = dict(zip(outs, s.run(outs, f)))
            ys.append(r["wav_out"].reshape(-1))
            for c in c_state:
                c_state[c] = r[c.replace("_in", "_out")]
        return np.concatenate(ys)[256 : 256 + len(xp) - 512]

    def sisdr(est, ref):
        a = np.dot(est, ref) / np.dot(ref, ref)
        e = a * ref
        return 10 * np.log10((e ** 2).sum() / (((est - e) ** 2).sum() + 1e-12))

    A = take(me_files, 6)
    B = take(ts_files, 6)
    print("[dbon_eval2] other voice alone (attenuation dB):")
    for name, h in [
        ("dry", None), ("rt0.15 drr+10", ir(0.15, 10)),
        ("rt0.2 drr+3", ir(0.2, 3)), ("rt0.3 drr0", ir(0.3, 0)), ("rt0.5 drr-5", ir(0.5, -5)),
    ]:
        x = B * 0.5 if h is None else room(B * 0.5, h)
        yo = run_wav(x)
        print(f"  {name:15s} {db(yo) - db(x):+6.1f}")
    print("[dbon_eval2] me + other overlap (SI-SDR of me, input -> output):")
    for name, h in [("dry other", None), ("rt0.2 drr+3", ir(0.2, 3)), ("rt0.5 drr-5", ir(0.5, -5))]:
        o = B * 0.5 if h is None else room(B * 0.5, h)
        x = A + o
        yo = run_wav(x)
        print(f"  {name:15s} {sisdr(x, A):+6.1f} -> {sisdr(yo, A):+6.1f}")
    yo = run_wav(A)
    print("[dbon_eval2] me alone SI-SDR out vs in:", round(float(sisdr(yo, A)), 1))
    noise = (rng.standard_normal(len(A)) * 0.02).astype(np.float32)
    yo = run_wav(A + noise)
    print("[dbon_eval2] me + white noise:", round(float(sisdr(A + noise, A)), 1), "->", round(float(sisdr(yo, A)), 1))


if __name__ == "__main__":
    for p in sys.argv[1:]:
        eval_locked(p)
