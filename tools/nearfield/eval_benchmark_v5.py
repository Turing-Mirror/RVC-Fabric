"""Unified evaluator for the v5 disjoint commercial benchmarks (`dev` and sealed `holdout`).

IMPORTANT ANTI-OVERFITTING RULE:
- During model development and checkpoint selection, run ONLY on `temp/eval_v5/dev`.
- Run on `temp/eval_v5/holdout` EXACTLY ONCE at finalization (with `--allow-holdout`) to
  produce the official side-by-side comparison table against Dabing and `nearfield_v3.onnx`.

Usage:
  Runtime/python.exe tools/nearfield/eval_benchmark_v5.py \
      --suite temp/eval_v5/dev \
      --models dabing=F:/Dev/Dabing/DubbingVC/dbon_decrypted.onnx \
               v3=temp/acceptance/nearfield_v3.onnx \
               cand=path/to/candidate.onnx \
      --out temp/eval_v5/dev_report.json
"""
from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path
import typing as tp

import numpy as np
import onnxruntime as ort
import soundfile as sf

SR = 16000


def db_rms(x: np.ndarray) -> float:
    return float(10.0 * np.log10(float(np.mean(x.astype(np.float64) ** 2)) + 1e-12))


def sisdr_db(est: np.ndarray, ref: np.ndarray) -> float:
    est = est.astype(np.float64)
    ref = ref.astype(np.float64)
    ref_p = float(np.dot(ref, ref)) + 1e-12
    dot = float(np.dot(est, ref))
    proj = (dot / ref_p) * ref
    err = est - proj
    val = 10.0 * math.log10((float(np.dot(proj, proj)) + 1e-12) / (float(np.dot(err, err)) + 1e-12))
    return float(val if dot > 0 else -abs(val) - 10.0)


def snr_db(est: np.ndarray, ref: np.ndarray) -> float:
    est = est.astype(np.float64)
    ref = ref.astype(np.float64)
    return float(10.0 * math.log10((float(np.sum(ref ** 2)) + 1e-12) / (float(np.sum((est - ref) ** 2)) + 1e-12)))


class StreamingRunner:
    def __init__(self, onnx_path: str):
        self.path = onnx_path
        self.sess = ort.InferenceSession(onnx_path, providers=["CPUExecutionProvider"])
        self.ins = {i.name: i for i in self.sess.get_inputs()}
        self.outs = [o.name for o in self.sess.get_outputs()]
        self.cache_names = [n for n in self.ins if n.startswith("cache")]

    def run_wav(self, x: np.ndarray) -> np.ndarray:
        cache = {n: np.zeros(self.ins[n].shape, np.float32) for n in self.cache_names}
        L = len(x)
        pad = (256 - (L % 256)) % 256 + 512
        xp = np.concatenate([x.astype(np.float32), np.zeros(pad, np.float32)])
        ys = []
        for k in range(len(xp) // 256):
            feed = dict(cache)
            feed["wav_in"] = xp[k * 256 : (k + 1) * 256][None]
            res = dict(zip(self.outs, self.sess.run(self.outs, feed)))
            ys.append(res["wav_out"].reshape(-1))
            for c in self.cache_names:
                cache[c] = res[c.replace("_in", "_out")]
        return np.concatenate(ys)[256 : 256 + L]

    def bench_ms(self, n_warm: int = 80, n_frames: int = 1000, trials: int = 3) -> tp.Dict[str, float]:
        cache = {n: np.zeros(self.ins[n].shape, np.float32) for n in self.cache_names}
        wav = np.random.default_rng(0).standard_normal((1, 256)).astype(np.float32) * 0.05
        for _ in range(n_warm):
            feed = dict(cache)
            feed["wav_in"] = wav
            res = dict(zip(self.outs, self.sess.run(self.outs, feed)))
            for c in self.cache_names:
                cache[c] = res[c.replace("_in", "_out")]
        ms_list = []
        for _ in range(trials):
            t0 = time.perf_counter()
            for _ in range(n_frames):
                feed = dict(cache)
                feed["wav_in"] = wav
                res = dict(zip(self.outs, self.sess.run(self.outs, feed)))
                for c in self.cache_names:
                    cache[c] = res[c.replace("_in", "_out")]
            ms_list.append((time.perf_counter() - t0) / n_frames * 1000.0)
        ms_list.sort()
        return {"min_ms": round(ms_list[0], 3), "med_ms": round(ms_list[len(ms_list) // 2], 3)}


def eval_model_on_suite(runner: StreamingRunner, suite_dir: Path, manifest: dict, fast: bool = False) -> dict:
    sc = manifest["scenarios"]

    def read(rel: str) -> np.ndarray:
        x, sr = sf.read(suite_dir / rel, dtype="float32")
        assert sr == SR
        return x

    res: tp.Dict[str, tp.Any] = {}
    res["cpu_ms"] = runner.bench_ms(n_frames=600 if fast else 1000, trials=3)

    # S1: Me alone clean (overall + by lang + by bucket + gain sweep on 6 clips)
    s1_all, s1_snr, s1_gain_err = [], [], []
    by_lang: tp.Dict[str, tp.List[float]] = {"zh": [], "ja": [], "en": []}
    by_bkt: tp.Dict[str, tp.List[float]] = {"male": [], "female": [], "high_f0_female": []}
    items = sc["s1_me_clean"][::2] if fast else sc["s1_me_clean"]
    for it in items:
        x = read(it["mix"])
        y = runner.run_wav(x)
        sd = sisdr_db(y, x)
        s1_all.append(sd)
        s1_snr.append(snr_db(y, x))
        s1_gain_err.append(abs(db_rms(y) - db_rms(x)))
        if it["lang"] in by_lang:
            by_lang[it["lang"]].append(sd)
        if it["bucket"] in by_bkt:
            by_bkt[it["bucket"]].append(sd)
    gain_sweep = {}
    for g in (0.15, 0.5, 1.5):
        gs = []
        for it in sc["s1_me_clean"][:6]:
            x = read(it["mix"]) * g
            y = runner.run_wav(x)
            gs.append(sisdr_db(y, x))
        gain_sweep[f"{g}x"] = round(float(np.mean(gs)), 2)
    res["s1_me_clean"] = {
        "sisdr_mean": round(float(np.mean(s1_all)), 2),
        "sisdr_min": round(float(np.min(s1_all)), 2),
        "snr_mean": round(float(np.mean(s1_snr)), 2),
        "abs_gain_err_db": round(float(np.mean(s1_gain_err)), 3),
        "by_lang": {k: round(float(np.mean(v)), 2) for k, v in by_lang.items() if v},
        "by_bucket": {k: round(float(np.mean(v)), 2) for k, v in by_bkt.items() if v},
        "gain_sweep_sisdr": gain_sweep,
    }

    # S2: Me real mic / mild near-room
    s2_ihm_sd, s2_ihm_g, s2_near_sd, s2_near_g = [], [], [], []
    for it in sc["s2_me_real_mic_near"]:
        x = read(it["mix"])
        r = read(it["ref"])
        y = runner.run_wav(x)
        if it["kind"] == "real_ami_ihm":
            s2_ihm_sd.append(sisdr_db(y, r))
            s2_ihm_g.append(db_rms(y) - db_rms(x))
        else:
            s2_near_sd.append(sisdr_db(y, r))
            s2_near_g.append(db_rms(y) - db_rms(x))
    res["s2_me_real_mic_near"] = {
        "ami_ihm_sisdr": round(float(np.mean(s2_ihm_sd)), 2) if s2_ihm_sd else None,
        "ami_ihm_gain_db": round(float(np.mean(s2_ihm_g)), 2) if s2_ihm_g else None,
        "unseen_mic_near_sisdr": round(float(np.mean(s2_near_sd)), 2) if s2_near_sd else None,
        "unseen_mic_near_gain_db": round(float(np.mean(s2_near_g)), 2) if s2_near_g else None,
    }

    # S3: Nearby dry other (pass-through)
    s3_att = []
    for it in (sc["s3_dry_other"][::2] if fast else sc["s3_dry_other"]):
        x = read(it["mix"])
        y = runner.run_wav(x)
        s3_att.append(db_rms(y) - db_rms(x))
    res["s3_dry_other"] = {
        "atten_mean_db": round(float(np.mean(s3_att)), 2),
        "atten_min_db": round(float(np.min(s3_att)), 2),
    }

    # S4: Medium-distance other alone
    s4_real, s4_cal, s4_hi = [], [], []
    for it in sc["s4_med_other"]:
        x = read(it["mix"])
        y = runner.run_wav(x)
        a = db_rms(y) - db_rms(x)
        if it["kind"] == "but_real_med":
            s4_real.append(a)
        else:
            s4_cal.append(a)
        if it.get("bucket") == "high_f0_female":
            s4_hi.append(a)
    res["s4_med_other"] = {
        "real_but_med_db": round(float(np.mean(s4_real)), 2) if s4_real else None,
        "cal_rt02_db": round(float(np.mean(s4_cal)), 2) if s4_cal else None,
        "high_f0_med_db": round(float(np.mean(s4_hi)), 2) if s4_hi else None,
    }

    # S5: Far-field other alone (real BUT far RIRs + calibrated rt0.5)
    s5_real, s5_cal, s5_hi = [], [], []
    for it in sc["s5_far_other_rir"]:
        x = read(it["mix"])
        y = runner.run_wav(x)
        a = db_rms(y) - db_rms(x)
        if it["kind"] == "but_real_far":
            s5_real.append(a)
        else:
            s5_cal.append(a)
        if it.get("bucket") == "high_f0_female":
            s5_hi.append(a)
    res["s5_far_other_rir"] = {
        "real_but_far_db": round(float(np.mean(s5_real)), 2) if s5_real else None,
        "cal_rt05_db": round(float(np.mean(s5_cal)), 2) if s5_cal else None,
        "high_f0_far_db": round(float(np.mean(s5_hi)), 2) if s5_hi else None,
    }

    # S6: REAL RECORDED far-field room speech (AMI SDM)
    s6_att = []
    for it in sc["s6_real_room_far_ami_sdm"]:
        x = read(it["mix"])
        y = runner.run_wav(x)
        s6_att.append(db_rms(y) - db_rms(x))
    res["s6_real_room_far_ami_sdm"] = {
        "atten_mean_db": round(float(np.mean(s6_att)), 2) if s6_att else None,
        "atten_median_db": round(float(np.median(s6_att)), 2) if s6_att else None,
    }

    # S7: Double-talk Me + Far-Field Other
    s7_groups: tp.Dict[str, tp.List[tp.Tuple[float, float]]] = {
        "all": [], "but_real_far": [], "high_f0_pair": [], "real_ami_sdm_interf": [],
        "zh": [], "ja": [], "en": [],
    }
    for it in sc["s7_overlap_far"]:
        x = read(it["mix"])
        r = read(it["ref"])
        y = runner.run_wav(x)
        si_in = sisdr_db(x, r)
        si_out = sisdr_db(y, r)
        s7_groups["all"].append((si_in, si_out))
        if it["kind"] in s7_groups:
            s7_groups[it["kind"]].append((si_in, si_out))
        if it["lang"] in s7_groups:
            s7_groups[it["lang"]].append((si_in, si_out))
    res["s7_overlap_far"] = {
        k: {
            "in_sisdr": round(float(np.mean([p[0] for p in v])), 2),
            "out_sisdr": round(float(np.mean([p[1] for p in v])), 2),
            "delta_db": round(float(np.mean([p[1] - p[0] for p in v])), 2),
        }
        for k, v in s7_groups.items() if v
    }

    # S8: Double-talk Me + Medium-Distance Other
    s8_in, s8_out = [], []
    for it in sc["s8_overlap_med"]:
        x = read(it["mix"])
        r = read(it["ref"])
        y = runner.run_wav(x)
        s8_in.append(sisdr_db(x, r))
        s8_out.append(sisdr_db(y, r))
    res["s8_overlap_med"] = {
        "in_sisdr": round(float(np.mean(s8_in)), 2),
        "out_sisdr": round(float(np.mean(s8_out)), 2),
        "delta_db": round(float(np.mean(np.array(s8_out) - np.array(s8_in))), 2),
    }

    # S9: Me + Unseen Background Noise
    s9_in, s9_out = [], []
    for it in sc["s9_me_noise"]:
        x = read(it["mix"])
        r = read(it["ref"])
        y = runner.run_wav(x)
        s9_in.append(sisdr_db(x, r))
        s9_out.append(sisdr_db(y, r))
    res["s9_me_noise"] = {
        "in_sisdr": round(float(np.mean(s9_in)), 2),
        "out_sisdr": round(float(np.mean(s9_out)), 2),
        "delta_db": round(float(np.mean(np.array(s9_out) - np.array(s9_in))), 2),
    }

    # S10: 5 Temporal Transitions
    t_res: tp.Dict[str, tp.Dict[str, tp.List[float]]] = {}
    for it in sc["s10_transitions"]:
        tt = it["type"]
        x = read(it["mix"])
        y = runner.run_wav(x)
        st = int(it["eval_start"])
        ln = int(it["eval_len"])
        xs = x[st : st + ln]
        ys = y[st : st + ln]
        t_res.setdefault(tt, {"first_0.5s": [], "first_1.0s": [], "full": []})
        if tt == "T4_far_imm_to_me":
            r = read(it["ref"])
            t_res[tt]["first_0.5s"].append(sisdr_db(ys[: SR // 2], r[: SR // 2]))
            t_res[tt]["first_1.0s"].append(sisdr_db(ys[:SR], r[:SR]))
            t_res[tt]["full"].append(sisdr_db(ys, r))
        else:
            t_res[tt]["first_0.5s"].append(db_rms(ys[: SR // 2]) - db_rms(xs[: SR // 2]))
            t_res[tt]["first_1.0s"].append(db_rms(ys[:SR]) - db_rms(xs[:SR]))
            t_res[tt]["full"].append(db_rms(ys) - db_rms(xs))
    res["s10_transitions"] = {
        tt: {k: round(float(np.mean(v)), 2) for k, v in d.items()}
        for tt, d in t_res.items()
    }
    return res


def print_comparison(results: tp.Dict[str, dict]) -> None:
    names = list(results.keys())
    hdr = f"{'Metric':38s} | " + " | ".join(f"{n:>14s}" for n in names)
    print("=" * len(hdr))
    print(hdr)
    print("-" * len(hdr))

    def row(label: str, fn):
        vals = []
        for n in names:
            v = fn(results[n])
            vals.append(f"{v:>14s}" if isinstance(v, str) else f"{v:14.2f}" if v is not None else f"{'N/A':>14s}")
        print(f"{label:38s} | " + " | ".join(vals))

    row("CPU ms/frame (median)", lambda r: f"{r['cpu_ms']['med_ms']:.3f} ms")
    row("CPU ms/frame (min)", lambda r: f"{r['cpu_ms']['min_ms']:.3f} ms")
    row("S1 Me Clean SI-SDR (all)", lambda r: r["s1_me_clean"]["sisdr_mean"])
    row("  S1 ZH / JA / EN", lambda r: f"{r['s1_me_clean']['by_lang'].get('zh',0):.1f}/{r['s1_me_clean']['by_lang'].get('ja',0):.1f}/{r['s1_me_clean']['by_lang'].get('en',0):.1f}")
    row("  S1 High-F0 Female SI-SDR", lambda r: r["s1_me_clean"]["by_bucket"].get("high_f0_female", 0))
    row("  S1 Gain 0.15x / 1.5x SI-SDR", lambda r: f"{r['s1_me_clean']['gain_sweep_sisdr']['0.15x']:.1f}/{r['s1_me_clean']['gain_sweep_sisdr']['1.5x']:.1f}")
    row("S2 Real AMI IHM SI-SDR", lambda r: r["s2_me_real_mic_near"]["ami_ihm_sisdr"])
    row("S2 Unseen Mic+NearRIR Gain dB", lambda r: r["s2_me_real_mic_near"]["unseen_mic_near_gain_db"])
    row("S3 Nearby Dry Other Atten dB", lambda r: r["s3_dry_other"]["atten_mean_db"])
    row("S4 Med Other (Real BUT) Atten dB", lambda r: r["s4_med_other"]["real_but_med_db"])
    row("S4 Med Other (Cal rt0.2) Atten dB", lambda r: r["s4_med_other"]["cal_rt02_db"])
    row("S5 Far Other (Real BUT) Atten dB", lambda r: r["s5_far_other_rir"]["real_but_far_db"])
    row("S5 Far Other (Cal rt0.5) Atten dB", lambda r: r["s5_far_other_rir"]["cal_rt05_db"])
    row("S5 Far Other (High-F0) Atten dB", lambda r: r["s5_far_other_rir"]["high_f0_far_db"])
    row("S6 REAL ROOM AMI SDM Atten dB", lambda r: r["s6_real_room_far_ami_sdm"]["atten_mean_db"])
    row("S7 Overlap Far ALL Out SI-SDR", lambda r: r["s7_overlap_far"]["all"]["out_sisdr"])
    row("  S7 Overlap BUT Real Far Out", lambda r: r["s7_overlap_far"]["but_real_far"]["out_sisdr"])
    row("  S7 Overlap High-F0+High-F0 Out", lambda r: r["s7_overlap_far"]["high_f0_pair"]["out_sisdr"])
    row("  S7 Overlap REAL AMI SDM Out", lambda r: r["s7_overlap_far"]["real_ami_sdm_interf"]["out_sisdr"])
    row("S8 Overlap Med Out SI-SDR", lambda r: r["s8_overlap_med"]["out_sisdr"])
    row("S9 Me + Unseen Noise Out SI-SDR", lambda r: r["s9_me_noise"]["out_sisdr"])
    row("T1 Sil(3s)->Far [0.5s / full] dB", lambda r: f"{r['s10_transitions']['T1_silence_to_far']['first_0.5s']:.1f}/{r['s10_transitions']['T1_silence_to_far']['full']:.1f}")
    row("T2 Me->Sil(3s)->Far [0.5s/full] dB", lambda r: f"{r['s10_transitions']['T2_me_sil_to_far']['first_0.5s']:.1f}/{r['s10_transitions']['T2_me_sil_to_far']['full']:.1f}")
    row("T3 Me->Imm Far [0.5s / full] dB", lambda r: f"{r['s10_transitions']['T3_me_imm_to_far']['first_0.5s']:.1f}/{r['s10_transitions']['T3_me_imm_to_far']['full']:.1f}")
    row("T4 Far->Imm Me [0.5s/full] SI-SDR", lambda r: f"{r['s10_transitions']['T4_far_imm_to_me']['first_0.5s']:.1f}/{r['s10_transitions']['T4_far_imm_to_me']['full']:.1f}")
    row("T5 Ov->Far Tail [0.5s / full] dB", lambda r: f"{r['s10_transitions']['T5_ov_to_far']['first_0.5s']:.1f}/{r['s10_transitions']['T5_ov_to_far']['full']:.1f}")
    print("=" * len(hdr))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", required=True, help="Path to dev or holdout suite dir")
    ap.add_argument("--models", nargs="+", required=True, help="name=path pairs")
    ap.add_argument("--out", default="", help="Optional JSON output path")
    ap.add_argument("--fast", action="store_true")
    ap.add_argument("--allow-holdout", action="store_true", help="Required guard to prevent accidental holdout runs")
    args = ap.parse_args()

    suite_dir = Path(args.suite)
    if "holdout" in str(suite_dir).lower() and not args.allow_holdout:
        raise SystemExit("Refusing to run sealed holdout suite without --allow-holdout!")

    manifest = json.loads((suite_dir / "manifest.json").read_text(encoding="utf-8"))
    results = {}
    for pair in args.models:
        name, path = pair.split("=", 1)
        print(f"\n>>> Evaluating [{name}] ({path}) on {suite_dir.name}...", flush=True)
        runner = StreamingRunner(path)
        results[name] = eval_model_on_suite(runner, suite_dir, manifest, fast=args.fast)

    print_comparison(results)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps({"suite": manifest["split"], "summary": manifest["clean_pool_summary"], "results": results}, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Saved JSON report to {args.out}")


if __name__ == "__main__":
    main()
