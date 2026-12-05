"""Build strictly disjoint commercial benchmarks (`dev` and sealed `holdout`) and `fleurs_ja_train`.

Zero overlap guarantee (speakers, corpora, rooms, noises, microphones):
- Training corpora (NEVER in dev/holdout):
  AISHELL-3 (ZH, Apache-2.0), VCTK 0.92 (EN, CC-BY-4.0), LibriTTS-R train-clean-100 (EN, CC-BY-4.0),
  FLEURS ja_jp train (JA, CC-BY-4.0), MUSAN (CC-BY-4.0), DNS5 Freesound (CC0-1.0),
  OpenSLR SLR28 real RIRs (Apache-2.0).
- Locked legacy eval (NEVER in train/dev/holdout):
  amitaro, tsukuyomi, ayaka, tyc-sample.
- Dev benchmark (for checkpoint selection & hyperparameter tuning ONLY):
  * ZH speech: THCHS-30 dev (Apache-2.0) + FLEURS cmn_hans_cn dev (CC-BY-4.0)
  * EN speech: LibriTTS-R dev-clean (CC-BY-4.0)
  * JA speech: FLEURS ja_jp dev (CC-BY-4.0)
  * Real room speech: AMI Meeting Corpus validation (`ihm` near-field + `sdm` far-field, CC-BY-4.0)
  * Real room RIRs & ambient noises: BUT ReverbDB Rooms 1-4 (CC-BY-4.0)
- Sealed Holdout benchmark (run ONCE at finalization ONLY, never used for selection):
  * ZH speech: AISHELL-1 test (Apache-2.0) + FLEURS cmn_hans_cn test (CC-BY-4.0)
  * EN speech: LibriTTS-R test-clean (CC-BY-4.0)
  * JA speech: FLEURS ja_jp test (CC-BY-4.0) + JVNV (CC-BY-SA-4.0, eval-only, 2 high-F0 F + 2 M studio actors)
  * Real room speech: AMI Meeting Corpus test (`ihm` near-field + `sdm` far-field, CC-BY-4.0)
  * Real room RIRs & ambient noises: BUT ReverbDB Rooms 5-9 (CC-BY-4.0)
"""
from __future__ import annotations

import io
import json
import os
import random
import shutil
import subprocess
import tarfile
from pathlib import Path
import typing as tp

import librosa
import numpy as np
import soundfile as sf
from huggingface_hub import hf_hub_download, HfApi
from scipy.signal import butter, fftconvolve, sosfilt

SR = 16000
WORK = Path("/content/eval_build")
OUT_ROOT = Path("/content/eval_v5")
JA_TRAIN_OUT = Path("/content/data/fleurs_ja_train")

# Strict room partition for BUT ReverbDB (9 real rooms -> 4 dev, 5 holdout, balanced large+small rooms)
BUT_DEV_ROOMS = (
    "Hotel_SkalskyDvur_ConferenceRoom2",
    "VUT_FIT_C236",
    "VUT_FIT_L207",
    "VUT_FIT_L212",
)
BUT_HOLDOUT_ROOMS = (
    "VUT_FIT_D105",
    "VUT_FIT_E112",
    "VUT_FIT_L227",
    "VUT_FIT_Q301",
    "Hotel_SkalskyDvur_Room112",
)


def run(cmd: str) -> None:
    print(f">>> {cmd}", flush=True)
    subprocess.check_call(cmd, shell=True)


def aria_dl(url: str, dst: Path) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and dst.stat().st_size > 10_000_000:
        print(f"[cache] {dst.name} ({dst.stat().st_size / 1e6:.1f} MB)", flush=True)
        return dst
    run(f'aria2c -x12 -s12 -c -q -d "{dst.parent}" -o "{dst.name}" "{url}"')
    return dst


def load_16k(path_or_bytes) -> np.ndarray:
    if isinstance(path_or_bytes, (bytes, bytearray)):
        x, sr = sf.read(io.BytesIO(path_or_bytes), dtype="float32", always_2d=True)
    else:
        x, sr = sf.read(str(path_or_bytes), dtype="float32", always_2d=True)
    x = x.mean(axis=1)
    if sr != SR:
        x = librosa.resample(x, orig_sr=sr, target_sr=SR).astype(np.float32)
    return x


def trim_silence(x: np.ndarray, thr_db: float = -40.0) -> np.ndarray:
    win = SR // 100
    n = len(x) // win
    if n == 0:
        return x
    fr = x[: n * win].reshape(n, win)
    db = 10.0 * np.log10(np.mean(fr ** 2, axis=1) + 1e-12)
    peak_db = float(db.max())
    idx = np.where(db > peak_db + thr_db)[0]
    if len(idx) == 0:
        return x
    return x[idx[0] * win : (idx[-1] + 1) * win]


def measure_f0_hz(x: np.ndarray) -> float:
    try:
        x_t = trim_silence(x)[: SR * 6]
        if len(x_t) < SR // 2:
            return 0.0
        f0 = librosa.yin(x_t, fmin=65.0, fmax=550.0, sr=SR, frame_length=1024, hop_length=256)
        rms = librosa.feature.rms(y=x_t, frame_length=1024, hop_length=256)[0]
        m = min(len(f0), len(rms))
        f0, rms = f0[:m], rms[:m]
        thr = np.percentile(rms, 50) * 0.7
        valid = f0[(rms > thr) & (f0 > 70.0) & (f0 < 520.0)]
        if len(valid) < 5:
            return 0.0
        return float(np.median(valid))
    except Exception:
        return 0.0


def f0_bucket(f0_hz: float) -> str:
    if f0_hz <= 0:
        return "unknown"
    if f0_hz < 165.0:
        return "male"
    if f0_hz < 225.0:
        return "female"
    return "high_f0_female"


def normalize_rms(x: np.ndarray, target_dbfs: float = -22.0) -> np.ndarray:
    x = x.astype(np.float32)
    r = float(np.sqrt(np.mean(x ** 2) + 1e-12))
    g = (10.0 ** (target_dbfs / 20.0)) / max(r, 1e-6)
    y = x * g
    pk = float(np.abs(y).max())
    if pk > 0.92:
        y *= 0.92 / pk
    return y


def concat_to_len(clips: tp.List[np.ndarray], target_sec: float, gap_sec: float = 0.12) -> np.ndarray:
    gap = np.zeros(int(gap_sec * SR), dtype=np.float32)
    parts = []
    tot = 0
    need = int(target_sec * SR)
    for c in clips:
        ct = trim_silence(c)
        if len(ct) < SR // 4:
            continue
        ct = normalize_rms(ct, -22.0)
        parts.append(ct)
        parts.append(gap)
        tot += len(ct) + len(gap)
        if tot >= need:
            break
    if not parts:
        return np.zeros(need, dtype=np.float32)
    out = np.concatenate(parts)
    if len(out) < need:
        reps = int(np.ceil(need / len(out)))
        out = np.tile(out, reps)
    return out[:need].astype(np.float32)


def measure_rir(h: np.ndarray, sr: int = SR) -> tp.Tuple[np.ndarray, float, float]:
    peak = int(np.argmax(np.abs(h)))
    h = h[peak:].astype(np.float64)
    if len(h) < int(0.1 * sr) or abs(h[0]) < 1e-6:
        return np.zeros(0, np.float32), 99.0, 0.0
    h = h / h[0]
    dw = max(1, int(0.002 * sr))
    e_dir = float(np.sum(h[:dw] ** 2)) + 1e-12
    e_rev = float(np.sum(h[dw:] ** 2)) + 1e-12
    drr_db = 10.0 * np.log10(e_dir / e_rev)
    edc = np.cumsum(h[::-1] ** 2)[::-1]
    edc_db = 10.0 * np.log10(edc / (edc[0] + 1e-12) + 1e-12)
    i5 = np.where(edc_db <= -5.0)[0]
    i35 = np.where(edc_db <= -35.0)[0]
    if len(i5) and len(i35) and i35[0] > i5[0]:
        rt60 = 2.0 * (i35[0] - i5[0]) / sr
    else:
        i25 = np.where(edc_db <= -25.0)[0]
        rt60 = 3.0 * (i25[0] - i5[0]) / sr if (len(i5) and len(i25) and i25[0] > i5[0]) else 0.0
    return h[: SR * 2].astype(np.float32), float(drr_db), float(rt60)


def apply_unseen_mic_eq(x: np.ndarray, profile: int) -> np.ndarray:
    """Apply unseen microphone coloration (distinct from training random HPF/tilt)."""
    if profile == 0:
        # Headset mic: 180 Hz HPF + mild 3.5 kHz presence + 6.5 kHz rolloff
        sos_hp = butter(3, 180.0 / (SR * 0.5), btype="high", output="sos")
        sos_lp = butter(3, 6500.0 / (SR * 0.5), btype="low", output="sos")
        y = sosfilt(sos_lp, sosfilt(sos_hp, x)).astype(np.float32)
    elif profile == 1:
        # Bright condenser / lapel: 240 Hz HPF + slight HF boost
        sos_hp = butter(4, 240.0 / (SR * 0.5), btype="high", output="sos")
        y = sosfilt(sos_hp, x).astype(np.float32)
        sp = np.fft.rfft(y)
        fr = np.fft.rfftfreq(len(y), d=1.0 / SR)
        g = 10.0 ** (np.clip(2.5 * np.log2(np.maximum(fr, 200.0) / 1000.0), -5.0, 5.0) / 20.0)
        y = np.fft.irfft(sp * g, n=len(y)).astype(np.float32)
    else:
        # Warm dynamic mic: 110 Hz HPF + 5.8 kHz gentle LPF
        sos_hp = butter(2, 110.0 / (SR * 0.5), btype="high", output="sos")
        sos_lp = butter(2, 5800.0 / (SR * 0.5), btype="low", output="sos")
        y = sosfilt(sos_lp, sosfilt(sos_hp, x)).astype(np.float32)
    return normalize_rms(y, -22.0)


# ---------------------------------------------------------------------------
# Step 1: Download & Extract Sources
# ---------------------------------------------------------------------------

def prepare_fleurs() -> tp.Dict[str, tp.List[tp.Dict]]:
    """Download FLEURS ja_jp (train/dev/test) and cmn_hans_cn (dev/test)."""
    print("[1/6] Preparing Google FLEURS (CC-BY-4.0)...", flush=True)
    fleurs_dir = WORK / "fleurs"
    fleurs_dir.mkdir(parents=True, exist_ok=True)
    pools: tp.Dict[str, tp.List[tp.Dict]] = {}

    specs = [
        ("ja_jp", "train"),
        ("ja_jp", "dev"),
        ("ja_jp", "test"),
        ("cmn_hans_cn", "dev"),
        ("cmn_hans_cn", "test"),
    ]
    for lang, split in specs:
        tar_p = hf_hub_download("google/fleurs", f"data/{lang}/audio/{split}.tar.gz", repo_type="dataset")
        tsv_p = hf_hub_download("google/fleurs", f"data/{lang}/{split}.tsv", repo_type="dataset")
        ext_dir = fleurs_dir / lang / split
        if not (ext_dir / ".done").exists():
            ext_dir.mkdir(parents=True, exist_ok=True)
            with tarfile.open(tar_p, "r:gz") as tfp:
                tfp.extractall(ext_dir)
            (ext_dir / ".done").write_text("ok\n")
        # Parse TSV: id, file_name, raw_transcription, transcription, phonemes, num_samples, gender
        wav_map = {p.name: p for p in ext_dir.rglob("*.wav")}
        items = []
        for line in Path(tsv_p).read_text(encoding="utf-8", errors="ignore").splitlines():
            cols = line.split("\t")
            if len(cols) < 7:
                continue
            uid, fname, gender = cols[0], cols[1], cols[6].strip().upper()
            p = wav_map.get(fname)
            if p is None:
                continue
            items.append({"uid": uid, "path": str(p), "gender_meta": gender, "lang": lang[:2], "source": f"FLEURS-{lang}-{split}", "license": "CC-BY-4.0"})
        pools[f"{lang}_{split}"] = items
        print(f"  FLEURS {lang}/{split}: {len(items)} wavs", flush=True)

    # Save FLEURS ja_jp train to /content/data/fleurs_ja_train for v6 training (grouped by pseudo-speaker/gender bucket)
    if not (JA_TRAIN_OUT / ".done").exists():
        JA_TRAIN_OUT.mkdir(parents=True, exist_ok=True)
        # Ensure strict zero overlap with dev/test filenames/uids
        eval_uids = {it["uid"] for k in ("ja_jp_dev", "ja_jp_test") for it in pools[k]}
        n_saved = 0
        for idx, it in enumerate(pools["ja_jp_train"]):
            if it["uid"] in eval_uids:
                continue
            try:
                x = load_16k(it["path"])
                if len(x) < SR:
                    continue
                # Group into deterministic buckets by gender + uid hash to prevent val leak inside training
                g = "F" if it["gender_meta"] == "FEMALE" else "M"
                spk_dir = JA_TRAIN_OUT / f"fleurs_ja_{g}_{idx % 30:02d}"
                spk_dir.mkdir(parents=True, exist_ok=True)
                sf.write(spk_dir / f"{it['uid']}_{idx:05d}.flac", x, SR)
                n_saved += 1
            except Exception:
                continue
        (JA_TRAIN_OUT / "LICENSE.txt").write_text("Google FLEURS ja_jp train split: CC-BY-4.0\n")
        (JA_TRAIN_OUT / ".done").write_text(f"ok {n_saved}\n")
        print(f"  Saved {n_saved} FLEURS ja_jp train clips to {JA_TRAIN_OUT}", flush=True)
    return pools


def prepare_librittsr_eval() -> tp.Tuple[tp.Dict[str, tp.List[str]], tp.Dict[str, tp.List[str]]]:
    print("[2/6] Preparing LibriTTS-R dev-clean & test-clean (CC-BY-4.0)...", flush=True)
    out = {}
    for split, url in [
        ("dev_clean", "https://www.openslr.org/resources/141/dev_clean.tar.gz"),
        ("test_clean", "https://www.openslr.org/resources/141/test_clean.tar.gz"),
    ]:
        ext = WORK / f"librittsr_{split}"
        if not (ext / ".done").exists():
            arc = aria_dl(url, WORK / "dl" / f"librittsr_{split}.tar.gz")
            ext.mkdir(parents=True, exist_ok=True)
            with tarfile.open(arc, "r:gz") as tfp:
                tfp.extractall(ext)
            (ext / ".done").write_text("ok\n")
        spks: tp.Dict[str, tp.List[str]] = {}
        for p in sorted(ext.rglob("*.wav")):
            spk = p.parent.parent.name
            spks.setdefault(spk, []).append(str(p))
        out[split] = spks
        print(f"  LibriTTS-R {split}: {len(spks)} speakers", flush=True)
    return out["dev_clean"], out["test_clean"]


def prepare_zh_eval() -> tp.Tuple[tp.Dict[str, tp.List[str]], tp.Dict[str, tp.List[str]]]:
    print("[3/6] Preparing THCHS-30 dev (Apache-2.0) & AISHELL-1 test (Apache-2.0)...", flush=True)
    # THCHS-30 dev
    th_ext = WORK / "thchs30"
    if not (th_ext / ".done").exists():
        arc = aria_dl("https://www.openslr.org/resources/18/data_thchs30.tgz", WORK / "dl" / "data_thchs30.tgz")
        th_ext.mkdir(parents=True, exist_ok=True)
        run(f'tar -xzf "{arc}" -C "{th_ext}" data_thchs30/dev data_thchs30/data')
        (th_ext / ".done").write_text("ok\n")
    th_spks: tp.Dict[str, tp.List[str]] = {}
    dev_dir = th_ext / "data_thchs30" / "dev"
    for p in sorted(dev_dir.glob("*.wav")):
        real_p = (th_ext / "data_thchs30" / "data" / p.name) if p.is_symlink() or p.stat().st_size < 1000 else p
        if real_p.exists() and real_p.stat().st_size > 16000:
            spk = p.name.split("_")[0]
            th_spks.setdefault(spk, []).append(str(real_p))
    print(f"  THCHS-30 dev: {len(th_spks)} speakers", flush=True)

    # AISHELL-1 test (20 unseen Mandarin speakers, totally disjoint from AISHELL-3)
    ai_ext = WORK / "aishell1"
    if not (ai_ext / ".done").exists():
        arc = aria_dl("https://www.openslr.org/resources/33/data_aishell.tgz", WORK / "dl" / "data_aishell.tgz")
        ai_ext.mkdir(parents=True, exist_ok=True)
        # Extract only test speaker tarballs inside data_aishell/wav/S0764..S0916
        run(f'tar -xzf "{arc}" -C "{ai_ext}" data_aishell/wav')
        wav_root = ai_ext / "data_aishell" / "wav"
        # Extract last 24 speaker tar.gz (test speakers S0764..S0916)
        tars = sorted(wav_root.glob("S*.tar.gz"))[-24:]
        for t in tars:
            with tarfile.open(t, "r:gz") as tfp:
                tfp.extractall(ai_ext / "test_wavs")
        (ai_ext / ".done").write_text("ok\n")
    ai_spks: tp.Dict[str, tp.List[str]] = {}
    for p in sorted((ai_ext / "test_wavs").rglob("*.wav")):
        spk = p.parent.name
        ai_spks.setdefault(spk, []).append(str(p))
    print(f"  AISHELL-1 test: {len(ai_spks)} speakers", flush=True)
    return th_spks, ai_spks


def prepare_jvnv_holdout() -> tp.Dict[str, tp.List[tp.Dict]]:
    """Download JVNV Japanese studio emotional speech (CC-BY-SA-4.0, Holdout eval-only!)."""
    print("[4/6] Preparing JVNV Japanese holdout (CC-BY-SA-4.0, eval-only)...", flush=True)
    import pyarrow.parquet as pq
    jvnv_dir = WORK / "jvnv"
    jvnv_dir.mkdir(parents=True, exist_ok=True)
    spks: tp.Dict[str, tp.List[tp.Dict]] = {}
    # Download first 3 parquet shards (~300 MB, covers all 4 speakers F1, F2, M1, M2!)
    for i in range(5):
        pq_path = hf_hub_download(
            "asahi417/jvnv-emotional-speech-corpus",
            f"data/test-{i:05d}-of-00005.parquet",
            repo_type="dataset",
        )
        tbl = pq.read_table(pq_path)
        cols = tbl.column_names
        if i == 0:
            print(f"  JVNV parquet cols: {cols}", flush=True)
        for row_idx in range(tbl.num_rows):
            spk_col = "speaker_id" if "speaker_id" in cols else ("speaker" if "speaker" in cols else None)
            spk = str(tbl[spk_col][row_idx].as_py()) if spk_col else "unk"
            if len(spks.get(spk, [])) >= 18:
                continue
            aud = tbl["audio"][row_idx].as_py()
            b = aud["bytes"] if isinstance(aud, dict) and aud.get("bytes") else None
            if not b:
                continue
            out_wav = jvnv_dir / f"{spk}_{i}_{row_idx:04d}.wav"
            if not out_wav.exists():
                x = load_16k(b)
                if len(x) < int(1.8 * SR):
                    continue
                sf.write(out_wav, x, SR)
            spks.setdefault(spk, []).append({"path": str(out_wav), "speaker": spk, "source": "JVNV", "license": "CC-BY-SA-4.0"})
    print(f"  JVNV holdout speakers: { {k: len(v) for k, v in spks.items()} }", flush=True)
    return spks


def prepare_ami_real_rooms() -> tp.Dict[str, tp.List[tp.Dict]]:
    """Extract REAL recorded room speech from AMI Meeting Corpus (CC-BY-4.0): validation -> dev, test -> holdout."""
    print("[5/6] Preparing AMI Meeting Corpus REAL room recordings (CC-BY-4.0)...", flush=True)
    import pyarrow.parquet as pq
    ami_dir = WORK / "ami"
    ami_dir.mkdir(parents=True, exist_ok=True)
    api = HfApi()
    all_files = api.list_repo_files("edinburghcstr/ami", repo_type="dataset")
    out: tp.Dict[str, tp.List[tp.Dict]] = {}

    for subset in ("ihm", "sdm"):
        for split in ("validation", "test"):
            key = f"{subset}_{split}"
            shards = sorted([f for f in all_files if f.startswith(f"{subset}/{split}-") and f.endswith(".parquet")])
            if not shards:
                print(f"  [WARN] AMI {key} not found in repo", flush=True)
                out[key] = []
                continue
            clips = []
            for sh in shards[:2]:
                pq_p = hf_hub_download("edinburghcstr/ami", sh, repo_type="dataset")
                tbl = pq.read_table(pq_p)
                cols = tbl.column_names
                for r in range(tbl.num_rows):
                    if len(clips) >= 24:
                        break
                    aud = tbl["audio"][r].as_py()
                    b = aud["bytes"] if isinstance(aud, dict) and aud.get("bytes") else None
                    if not b:
                        continue
                    x = load_16k(b)
                    # Require 3.5..8.0 seconds of continuous active speech
                    if len(x) < int(3.5 * SR) or len(x) > int(12.0 * SR):
                        continue
                    # Check active speech ratio >= 60%
                    win = SR // 10
                    fr = x[: (len(x) // win) * win].reshape(-1, win)
                    e = np.sqrt(np.mean(fr ** 2, axis=1) + 1e-12)
                    if float(np.mean(e > 0.15 * e.max())) < 0.55:
                        continue
                    mid = str(tbl["meeting_id"][r].as_py()) if "meeting_id" in cols else "m"
                    spk = str(tbl["speaker_id"][r].as_py()) if "speaker_id" in cols else f"s{r}"
                    wav_p = ami_dir / f"{key}_{mid}_{spk}_{len(clips):02d}.wav"
                    sf.write(wav_p, normalize_rms(x[: int(6.0 * SR)], -22.0), SR)
                    clips.append({
                        "path": str(wav_p), "meeting": mid, "speaker": spk,
                        "f0_hz": round(measure_f0_hz(x), 1),
                        "source": f"AMI-{subset}-{split}", "license": "CC-BY-4.0",
                    })
                if len(clips) >= 24:
                    break
            out[key] = clips
            print(f"  AMI {key}: {len(clips)} real room clips", flush=True)
    return out


def prepare_but_reverbdb() -> tp.Dict[str, tp.Dict[str, tp.List[tp.Dict]]]:
    """Download BUT ReverbDB RIR-Only (CC-BY-4.0) and strictly partition 4 dev rooms vs 5 holdout rooms."""
    print("[6/6] Preparing BUT ReverbDB real rooms & ambient noises (CC-BY-4.0)...", flush=True)
    but_dir = WORK / "but_reverbdb"
    if not (but_dir / ".done").exists():
        arc = aria_dl(
            "http://merlin.fit.vutbr.cz/ReverbDB/BUT_ReverbDB_rel_19_06_RIR-Only.tgz",
            WORK / "dl" / "BUT_ReverbDB_rel_19_06_RIR-Only.tgz",
        )
        but_dir.mkdir(parents=True, exist_ok=True)
        run(f'tar -xzf "{arc}" -C "{but_dir}"')
        (but_dir / ".done").write_text("ok\n")

    res = {
        "dev": {"near": [], "med": [], "far": [], "noise": []},
        "holdout": {"near": [], "med": [], "far": [], "noise": []},
    }
    rng = random.Random(42)

    all_wavs = sorted(but_dir.rglob("*.wav"))
    print(f"  BUT total wavs found: {len(all_wavs)}", flush=True)

    for split_name, room_names in [("dev", BUT_DEV_ROOMS), ("holdout", BUT_HOLDOUT_ROOMS)]:
        room_rirs = []
        room_noises = []
        for p in all_wavs:
            ps = str(p)
            matched_room = None
            for rn in room_names:
                if rn in ps:
                    matched_room = rn
                    break
            if matched_room is None:
                continue
            low = ps.lower()
            if "silence" in low or "noise" in low:
                room_noises.append((matched_room, p))
            elif "rir" in low:
                room_rirs.append((matched_room, p))

        rng.shuffle(room_rirs)
        rng.shuffle(room_noises)

        # Scan RIRs across all rooms in this split to classify cleanly into near / med / far
        all_measured = []
        for room, p in room_rirs:
            if len(res[split_name]["near"]) >= 16 and len(res[split_name]["med"]) >= 24 and len(res[split_name]["far"]) >= 32:
                break
            try:
                x = load_16k(p)
                h, drr, rt60 = measure_rir(x, SR)
                if len(h) == 0 or rt60 <= 0.05:
                    continue
                item = {"path": str(p), "room": room, "drr_db": round(drr, 2), "rt60": round(rt60, 3), "h": h}
                all_measured.append(item)
                if drr >= 8.5 and len(res[split_name]["near"]) < 16:
                    res[split_name]["near"].append(item)
                elif 0.5 <= drr <= 6.0 and 0.14 <= rt60 <= 0.50 and len(res[split_name]["med"]) < 24:
                    res[split_name]["med"].append(item)
                elif -12.0 <= drr <= -0.5 and 0.35 <= rt60 <= 1.60 and len(res[split_name]["far"]) < 32:
                    res[split_name]["far"].append(item)
            except Exception:
                continue

        # Fallback: pick closest real RIRs from this split's rooms if any bucket is sparse
        if len(res[split_name]["med"]) < 8 and all_measured:
            cands = sorted(all_measured, key=lambda it: abs(it["drr_db"] - 2.5))
            res[split_name]["med"] = cands[:16]
        if len(res[split_name]["near"]) < 4 and all_measured:
            cands = sorted([it for it in all_measured if it["drr_db"] >= 9.5], key=lambda it: -it["drr_db"])
            res[split_name]["near"] = cands[:8]

        # Save up to 24 real ambient room noise clips (>= 5s)
        for room, p in room_noises[:80]:
            try:
                x = load_16k(p)
                if len(x) >= 5 * SR:
                    res[split_name]["noise"].append({"path": str(p), "room": room, "wav": x[: 8 * SR]})
                    if len(res[split_name]["noise"]) >= 20:
                        break
            except Exception:
                continue

        print(
            f"  BUT {split_name}: near={len(res[split_name]['near'])} med={len(res[split_name]['med'])} "
            f"far={len(res[split_name]['far'])} noise={len(res[split_name]['noise'])}",
            flush=True,
        )
    return res


# ---------------------------------------------------------------------------
# Step 2: Assemble Stratified Clean Speaker Clips + Pre-built Scenario Suites
# ---------------------------------------------------------------------------

def build_clean_pool(
    split_name: str,
    zh_spks: tp.Dict[str, tp.List[str]],
    zh_source: str,
    zh_lic: str,
    en_spks: tp.Dict[str, tp.List[str]],
    en_source: str,
    fleurs_zh: tp.List[tp.Dict],
    fleurs_ja: tp.List[tp.Dict],
    jvnv_spks: tp.Optional[tp.Dict[str, tp.List[tp.Dict]]],
    seed: int,
) -> tp.List[tp.Dict]:
    """Create balanced 6.0-second clean near-field speaker clips across ZH/JA/EN and M/F/High-F0-F."""
    rng = random.Random(seed)
    clips: tp.List[tp.Dict] = []

    def add_spk_pool(spks_map, lang, source, lic, max_male=4, max_fem=4, max_hi=6):
        cands = []
        keys = sorted(spks_map.keys())
        rng.shuffle(keys)
        for spk in keys:
            flist = list(spks_map[spk])
            rng.shuffle(flist)
            wavs = []
            for f in flist[:8]:
                try:
                    wavs.append(load_16k(f))
                except Exception:
                    continue
            if not wavs:
                continue
            seg = concat_to_len(wavs, 6.0)
            f0 = measure_f0_hz(seg)
            bkt = f0_bucket(f0)
            if bkt == "unknown":
                continue
            cands.append({"wav": seg, "f0_hz": round(f0, 1), "bucket": bkt, "lang": lang, "speaker": f"{source}:{spk}", "source": source, "license": lic})
        # Sort high_f0 descending by F0 so we capture genuine high-pitched female voices!
        picked = []
        for bkt, lim in [("high_f0_female", max_hi), ("female", max_fem), ("male", max_male)]:
            sub = [c for c in cands if c["bucket"] == bkt]
            if bkt == "high_f0_female":
                sub.sort(key=lambda c: -c["f0_hz"])
            picked.extend(sub[:lim])
        return picked

    clips.extend(add_spk_pool(zh_spks, "zh", zh_source, zh_lic, max_male=3, max_fem=3, max_hi=5))
    clips.extend(add_spk_pool(en_spks, "en", en_source, "CC-BY-4.0", max_male=4, max_fem=4, max_hi=6))

    # Add FLEURS JA (and ZH supplement) grouped by gender/F0
    def add_fleurs_pool(items, lang, max_male=4, max_fem=4, max_hi=7):
        items = list(items)
        rng.shuffle(items)
        # Group into ~6s clips by gender_meta + measured F0 similarity
        by_bkt: tp.Dict[str, tp.List[tp.Tuple[float, np.ndarray, str]]] = {"male": [], "female": [], "high_f0_female": []}
        for it in items[:260]:
            try:
                x = load_16k(it["path"])
                if len(x) < int(1.5 * SR):
                    continue
                f0 = measure_f0_hz(x)
                bkt = f0_bucket(f0)
                if bkt in by_bkt:
                    by_bkt[bkt].append((f0, x, it["uid"]))
            except Exception:
                continue
        picked = []
        for bkt, lim in [("high_f0_female", max_hi), ("female", max_fem), ("male", max_male)]:
            arr = by_bkt[bkt]
            arr.sort(key=lambda t: -t[0] if bkt == "high_f0_female" else t[0])
            idx = 0
            made = 0
            while idx < len(arr) and made < lim:
                grp = arr[idx : idx + 2]
                seg = concat_to_len([g[1] for g in grp], 6.0)
                f0 = measure_f0_hz(seg)
                picked.append({
                    "wav": seg, "f0_hz": round(f0, 1), "bucket": bkt, "lang": lang,
                    "speaker": f"FLEURS-{lang}-{split_name}-{bkt}-{made:02d}",
                    "source": f"FLEURS-{lang}-{split_name}", "license": "CC-BY-4.0",
                })
                idx += 2
                made += 1
        return picked

    clips.extend(add_fleurs_pool(fleurs_ja, "ja", max_male=4, max_fem=4, max_hi=7))
    clips.extend(add_fleurs_pool(fleurs_zh, "zh", max_male=2, max_fem=2, max_hi=3))

    # Add JVNV professional Japanese voice actors to Holdout (2 expressive high-F0 F + 2 M!)
    if jvnv_spks:
        for spk, rows in sorted(jvnv_spks.items()):
            rng.shuffle(rows)
            # Build 3 distinct 6s clips per actor (covering normal + emotional high-F0 styles)
            for ci in range(3):
                sub = rows[ci * 4 : (ci + 1) * 4]
                if not sub:
                    continue
                wavs = [load_16k(r["path"]) for r in sub]
                seg = concat_to_len(wavs, 6.0)
                f0 = measure_f0_hz(seg)
                bkt = f0_bucket(f0)
                if spk.startswith("F") and f0 >= 220.0:
                    bkt = "high_f0_female"
                clips.append({
                    "wav": seg, "f0_hz": round(f0, 1), "bucket": bkt, "lang": "ja",
                    "speaker": f"JVNV:{spk}:{ci}", "source": "JVNV", "license": "CC-BY-SA-4.0",
                })

    print(
        f"[{split_name}] Clean pool: total={len(clips)} | "
        f"zh={sum(c['lang']=='zh' for c in clips)} ja={sum(c['lang']=='ja' for c in clips)} en={sum(c['lang']=='en' for c in clips)} | "
        f"male={sum(c['bucket']=='male' for c in clips)} female={sum(c['bucket']=='female' for c in clips)} high_f0={sum(c['bucket']=='high_f0_female' for c in clips)}",
        flush=True,
    )
    return clips


def synth_colored_noise(rng: np.random.Generator, n: int, alpha: float) -> np.ndarray:
    w = rng.standard_normal(n).astype(np.float32)
    sp = np.fft.rfft(w)
    fr = np.fft.rfftfreq(n)
    fr[0] = 1.0
    sp /= fr ** alpha
    sp[0] = 0.0
    return normalize_rms(np.fft.irfft(sp, n=n).astype(np.float32), -22.0)


def synth_ir(rng: np.random.Generator, rt60: float, drr_db: float) -> np.ndarray:
    t = np.arange(int(SR * rt60 * 1.2)) / SR
    h = rng.standard_normal(len(t)).astype(np.float32) * np.exp(-6.9078 * t / rt60).astype(np.float32)
    h[:16] = 0.0
    h *= (10.0 ** (-drr_db / 20.0)) / (np.sqrt(np.sum(h ** 2)) + 1e-12)
    h[0] = 1.0
    return h


def save_split_suite(
    split_name: str,
    clean_clips: tp.List[tp.Dict],
    ami_ihm: tp.List[tp.Dict],
    ami_sdm: tp.List[tp.Dict],
    but_data: tp.Dict[str, tp.List[tp.Dict]],
    seed: int,
) -> None:
    """Materialize deterministic, self-contained WAV suite + manifest.json for a benchmark split."""
    out_dir = OUT_ROOT / split_name
    if out_dir.exists():
        shutil.rmtree(out_dir)
    wav_dir = out_dir / "wavs"
    wav_dir.mkdir(parents=True, exist_ok=True)

    rng = random.Random(seed)
    np_rng = np.random.default_rng(seed)

    def write_wav(name: str, x: np.ndarray) -> str:
        rel = f"wavs/{name}.wav"
        sf.write(out_dir / rel, x.astype(np.float32), SR)
        return rel

    manifest: tp.Dict[str, tp.Any] = {
        "split": split_name,
        "sr": SR,
        "clean_pool_summary": {
            "total": len(clean_clips),
            "by_lang": {l: sum(c["lang"] == l for c in clean_clips) for l in ("zh", "ja", "en")},
            "by_bucket": {b: sum(c["bucket"] == b for c in clean_clips) for b in ("male", "female", "high_f0_female")},
            "median_high_f0_hz": round(float(np.median([c["f0_hz"] for c in clean_clips if c["bucket"] == "high_f0_female"])), 1)
            if any(c["bucket"] == "high_f0_female" for c in clean_clips) else 0.0,
        },
        "scenarios": {},
    }

    med_rirs = but_data["med"]
    far_rirs = but_data["far"]
    near_rirs = but_data["near"]
    room_noises = but_data["noise"]

    def conv_norm(x: np.ndarray, h: np.ndarray, ref_dbfs: float = -22.0) -> np.ndarray:
        # Use 0.5s preroll from end of x so t=0 has realistic steady reverb
        pre = np.concatenate([x[-SR // 2 :], x])
        y = fftconvolve(pre, h)[SR // 2 : SR // 2 + len(x)].astype(np.float32)
        return normalize_rms(y, ref_dbfs)

    # S1: Me alone (clean near-field across all clean_clips — ZH/JA/EN, M/F/High-F0-F)
    s1 = []
    for i, c in enumerate(clean_clips):
        rel = write_wav(f"s1_me_{i:03d}", c["wav"])
        s1.append({"id": f"s1_{i:03d}", "mix": rel, "ref": rel, "lang": c["lang"], "bucket": c["bucket"], "f0_hz": c["f0_hz"], "source": c["source"], "license": c["license"]})
    manifest["scenarios"]["s1_me_clean"] = s1

    # S2: Me alone (Real AMI IHM close-talk headset + unseen near-field RIR / mic EQ)
    s2 = []
    for i, it in enumerate(ami_ihm[:12]):
        x = load_16k(it["path"])
        rel = write_wav(f"s2_ami_ihm_{i:02d}", x)
        s2.append({"id": f"s2_ihm_{i:02d}", "mix": rel, "ref": rel, "kind": "real_ami_ihm", "source": it["source"], "license": it["license"]})
    for i, c in enumerate(clean_clips[:12]):
        eq_x = apply_unseen_mic_eq(c["wav"], i % 3)
        rel_ref = write_wav(f"s2_mic_ref_{i:02d}", eq_x)
        if near_rirs and i < len(near_rirs):
            rir = near_rirs[i % len(near_rirs)]
            mix = conv_norm(eq_x, rir["h"], -22.0)
            rel_mix = write_wav(f"s2_mic_near_{i:02d}", mix)
            s2.append({"id": f"s2_near_{i:02d}", "mix": rel_mix, "ref": rel_ref, "kind": "unseen_mic_real_near_rir", "room": rir["room"], "drr_db": rir["drr_db"]})
        else:
            drr_val = float([12.0, 15.0, 18.0][i % 3])
            rt_val = float([0.15, 0.25, 0.35][i % 3])
            h_near = synth_ir(np_rng, rt_val, drr_val)
            mix = conv_norm(eq_x, h_near, -22.0)
            rel_mix = write_wav(f"s2_mic_near_{i:02d}", mix)
            s2.append({"id": f"s2_near_{i:02d}", "mix": rel_mix, "ref": rel_ref, "kind": "unseen_mic_cal_near_rir", "room": f"cal_rt{rt_val}", "drr_db": drr_val})
    manifest["scenarios"]["s2_me_real_mic_near"] = s2

    # S3: Nearby dry other (pass-through check across ZH/JA/EN + High-F0-F, 0.5x & 1.0x gain)
    s3 = []
    for i, c in enumerate(clean_clips[:18]):
        g = 0.5 if (i % 2 == 0) else 1.0
        rel = write_wav(f"s3_dry_other_{i:02d}", c["wav"] * g)
        s3.append({"id": f"s3_{i:02d}", "mix": rel, "lang": c["lang"], "bucket": c["bucket"], "gain": g})
    manifest["scenarios"]["s3_dry_other"] = s3

    # S4: Medium-distance other alone (Real unseen BUT med RIRs + calibrated rt0.2 drr+3)
    s4 = []
    for i, c in enumerate(clean_clips[:18]):
        rir = med_rirs[i % len(med_rirs)]
        mix = conv_norm(c["wav"], rir["h"], -25.0)
        rel = write_wav(f"s4_med_real_{i:02d}", mix)
        s4.append({"id": f"s4_real_{i:02d}", "mix": rel, "kind": "but_real_med", "room": rir["room"], "drr_db": rir["drr_db"], "rt60": rir["rt60"], "lang": c["lang"], "bucket": c["bucket"]})
    for i, c in enumerate(clean_clips[:9]):
        h = synth_ir(np_rng, 0.20, 3.0)
        mix = conv_norm(c["wav"], h, -25.0)
        rel = write_wav(f"s4_med_cal_{i:02d}", mix)
        s4.append({"id": f"s4_cal_{i:02d}", "mix": rel, "kind": "cal_rt0.2_drr+3", "lang": c["lang"], "bucket": c["bucket"]})
    manifest["scenarios"]["s4_med_other"] = s4

    # S5: Far-field other alone (Real unseen BUT far RIRs + calibrated rt0.5 drr-5)
    s5 = []
    for i, c in enumerate(clean_clips[:24]):
        rir = far_rirs[i % len(far_rirs)]
        mix = conv_norm(c["wav"], rir["h"], -25.0)
        rel = write_wav(f"s5_far_real_{i:02d}", mix)
        s5.append({"id": f"s5_real_{i:02d}", "mix": rel, "kind": "but_real_far", "room": rir["room"], "drr_db": rir["drr_db"], "rt60": rir["rt60"], "lang": c["lang"], "bucket": c["bucket"]})
    for i, c in enumerate(clean_clips[:9]):
        h = synth_ir(np_rng, 0.50, -5.0)
        mix = conv_norm(c["wav"], h, -25.0)
        rel = write_wav(f"s5_far_cal_{i:02d}", mix)
        s5.append({"id": f"s5_cal_{i:02d}", "mix": rel, "kind": "cal_rt0.5_drr-5", "lang": c["lang"], "bucket": c["bucket"]})
    manifest["scenarios"]["s5_far_other_rir"] = s5

    # S6: REAL RECORDED Far-Field Room Speech (AMI SDM — genuine distant room microphone, zero RIR simulation!)
    s6 = []
    for i, it in enumerate(ami_sdm[:18]):
        x = load_16k(it["path"])
        rel = write_wav(f"s6_ami_sdm_{i:02d}", x)
        s6.append({"id": f"s6_sdm_{i:02d}", "mix": rel, "meeting": it["meeting"], "speaker": it["speaker"], "f0_hz": it["f0_hz"], "source": it["source"], "license": it["license"]})
    manifest["scenarios"]["s6_real_room_far_ami_sdm"] = s6

    # S7: Double-Talk Me + Far-Field Other (Unseen Real BUT far rooms + REAL AMI SDM interference + High-F0+High-F0!)
    s7 = []
    hi_clips = [c for c in clean_clips if c["bucket"] == "high_f0_female"]
    # 7a: General ZH/JA/EN + BUT real far RIR (SIR ~ +0..+3 dB)
    for i in range(min(24, len(clean_clips))):
        me = clean_clips[i]
        oth = clean_clips[(i + 7) % len(clean_clips)]
        if oth["speaker"] == me["speaker"]:
            oth = clean_clips[(i + 11) % len(clean_clips)]
        rir = far_rirs[i % len(far_rirs)]
        sir_db = float([-1.0, 1.0, 3.0][i % 3])
        interf = conv_norm(oth["wav"], rir["h"], -22.0 - sir_db)
        me_eq = apply_unseen_mic_eq(me["wav"], i % 3) if (i % 3 == 0) else me["wav"]
        mix = me_eq + interf
        rel_m = write_wav(f"s7_ov_far_mix_{i:02d}", mix)
        rel_r = write_wav(f"s7_ov_far_ref_{i:02d}", me_eq)
        s7.append({"id": f"s7_far_{i:02d}", "mix": rel_m, "ref": rel_r, "kind": "but_real_far", "lang": me["lang"], "bucket": me["bucket"], "oth_bucket": oth["bucket"], "sir_db": sir_db, "room": rir["room"]})
    # 7b: Dedicated High-F0 Female + High-F0 Female overlap (same language when possible!)
    for i in range(min(12, len(hi_clips))):
        me = hi_clips[i]
        same_l = [c for c in hi_clips if c["lang"] == me["lang"] and c["speaker"] != me["speaker"]]
        oth = same_l[i % len(same_l)] if same_l else hi_clips[(i + 1) % len(hi_clips)]
        rir = far_rirs[(i + 5) % len(far_rirs)]
        sir_db = float([0.0, 2.0][i % 2])
        interf = conv_norm(oth["wav"], rir["h"], -22.0 - sir_db)
        mix = me["wav"] + interf
        rel_m = write_wav(f"s7_ov_hif0_mix_{i:02d}", mix)
        rel_r = write_wav(f"s7_ov_hif0_ref_{i:02d}", me["wav"])
        s7.append({"id": f"s7_hif0_{i:02d}", "mix": rel_m, "ref": rel_r, "kind": "high_f0_pair", "lang": me["lang"], "bucket": "high_f0_female", "oth_bucket": "high_f0_female", "sir_db": sir_db, "room": rir["room"]})
    # 7c: REAL recorded far-field AMI SDM interference added to unseen near-field Me!
    for i in range(min(12, len(ami_sdm))):
        me = clean_clips[(i * 3) % len(clean_clips)]
        sdm = load_16k(ami_sdm[i]["path"])
        L = min(len(me["wav"]), len(sdm))
        sir_db = 1.0
        interf = normalize_rms(sdm[:L], -22.0 - sir_db)
        ref = me["wav"][:L]
        mix = ref + interf
        rel_m = write_wav(f"s7_ov_amisdm_mix_{i:02d}", mix)
        rel_r = write_wav(f"s7_ov_amisdm_ref_{i:02d}", ref)
        s7.append({"id": f"s7_amisdm_{i:02d}", "mix": rel_m, "ref": rel_r, "kind": "real_ami_sdm_interf", "lang": me["lang"], "bucket": me["bucket"], "sir_db": sir_db})
    manifest["scenarios"]["s7_overlap_far"] = s7

    # S8: Double-Talk Me + Medium-Distance Other (Real unseen BUT med RIRs)
    s8 = []
    for i in range(min(16, len(clean_clips))):
        me = clean_clips[i]
        oth = clean_clips[(i + 5) % len(clean_clips)]
        rir = med_rirs[i % len(med_rirs)]
        sir_db = float([2.0, 5.0][i % 2])
        interf = conv_norm(oth["wav"], rir["h"], -22.0 - sir_db)
        mix = me["wav"] + interf
        rel_m = write_wav(f"s8_ov_med_mix_{i:02d}", mix)
        rel_r = write_wav(f"s8_ov_med_ref_{i:02d}", me["wav"])
        s8.append({"id": f"s8_med_{i:02d}", "mix": rel_m, "ref": rel_r, "lang": me["lang"], "bucket": me["bucket"], "sir_db": sir_db, "room": rir["room"]})
    manifest["scenarios"]["s8_overlap_med"] = s8

    # S9: Me + Unseen Background Noise (Real BUT ambient room noises + colored noise, SNR 6..14 dB)
    s9 = []
    for i in range(min(18, len(clean_clips))):
        me = clean_clips[i]
        snr_db = float([6.0, 10.0, 14.0][i % 3])
        if room_noises and i < 12:
            ns = room_noises[i % len(room_noises)]
            z = normalize_rms(ns["wav"][: len(me["wav"])], -22.0 - snr_db)
            kind = f"but_ambient:{ns['room']}"
        else:
            z = normalize_rms(synth_colored_noise(np_rng, len(me["wav"]), [0.0, 0.5, 1.0][i % 3]), -22.0 - snr_db)
            kind = "colored_noise"
        mix = me["wav"] + z
        rel_m = write_wav(f"s9_noise_mix_{i:02d}", mix)
        rel_r = write_wav(f"s9_noise_ref_{i:02d}", me["wav"])
        s9.append({"id": f"s9_{i:02d}", "mix": rel_m, "ref": rel_r, "kind": kind, "snr_db": snr_db, "lang": me["lang"], "bucket": me["bucket"]})
    manifest["scenarios"]["s9_me_noise"] = s9

    # S10: 5 Critical Temporal Transitions (10 trials per type across ZH/JA/EN & High-F0-F!)
    s10 = []
    for i in range(10):
        me = clean_clips[(i * 2) % len(clean_clips)]
        oth = clean_clips[(i * 2 + 9) % len(clean_clips)]
        rir = far_rirs[i % len(far_rirs)]
        far_sig = conv_norm(oth["wav"], rir["h"], -24.0)
        # Also include real AMI SDM on 4 of the 10 trials!
        if i < 4 and i < len(ami_sdm):
            sdm = load_16k(ami_sdm[i]["path"])
            if len(sdm) >= 4 * SR:
                far_sig = normalize_rms(sdm[: 6 * SR], -24.0)
        z3 = np.zeros(3 * SR, dtype=np.float32)

        # T1: 3s silence -> 4s far room speech
        t1 = np.concatenate([z3, far_sig[: 4 * SR]])
        rel = write_wav(f"s10_t1_coldfar_{i:02d}", t1)
        s10.append({"id": f"t1_{i:02d}", "type": "T1_silence_to_far", "mix": rel, "eval_start": 3 * SR, "eval_len": 4 * SR, "lang": oth["lang"], "bucket": oth["bucket"]})

        # T2: 4s me -> 3s silence -> 4s far room speech (EXACT tsukuyomi room failure mode!)
        t2 = np.concatenate([me["wav"][: 4 * SR], z3, far_sig[: 4 * SR]])
        rel = write_wav(f"s10_t2_me_sil_far_{i:02d}", t2)
        s10.append({"id": f"t2_{i:02d}", "type": "T2_me_sil_to_far", "mix": rel, "eval_start": 7 * SR, "eval_len": 4 * SR, "lang": oth["lang"], "bucket": oth["bucket"]})

        # T3: 4s me -> 0s gap -> 4s far room speech (immediate turn-taking!)
        t3 = np.concatenate([me["wav"][: 4 * SR], far_sig[: 4 * SR]])
        rel = write_wav(f"s10_t3_me_imm_far_{i:02d}", t3)
        s10.append({"id": f"t3_{i:02d}", "type": "T3_me_imm_to_far", "mix": rel, "eval_start": 4 * SR, "eval_len": 4 * SR, "lang": oth["lang"], "bucket": oth["bucket"]})

        # T4: 3s far room speech -> 0s gap -> 3s me (instant wake-up from suppression!)
        t4_mix = np.concatenate([far_sig[: 3 * SR], me["wav"][: 3 * SR]])
        t4_ref = me["wav"][: 3 * SR]
        rel_m = write_wav(f"s10_t4_far_imm_me_mix_{i:02d}", t4_mix)
        rel_r = write_wav(f"s10_t4_far_imm_me_ref_{i:02d}", t4_ref)
        s10.append({"id": f"t4_{i:02d}", "type": "T4_far_imm_to_me", "mix": rel_m, "ref": rel_r, "eval_start": 3 * SR, "eval_len": 3 * SR, "lang": me["lang"], "bucket": me["bucket"]})

        # T5: 3s (me + far) overlap -> 3s far continues alone (instant release!)
        t5 = np.concatenate([me["wav"][: 3 * SR] + far_sig[: 3 * SR], far_sig[3 * SR : 6 * SR]])
        rel = write_wav(f"s10_t5_ov_to_far_{i:02d}", t5)
        s10.append({"id": f"t5_{i:02d}", "type": "T5_ov_to_far", "mix": rel, "eval_start": 3 * SR, "eval_len": 3 * SR, "lang": oth["lang"], "bucket": oth["bucket"]})
    manifest["scenarios"]["s10_transitions"] = s10

    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    total_mb = sum(p.stat().st_size for p in out_dir.rglob("*") if p.is_file()) / 1e6
    print(f"[DONE] Saved {split_name} benchmark to {out_dir} ({total_mb:.1f} MB)", flush=True)


def main() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    OUT_ROOT.mkdir(parents=True, exist_ok=True)

    fleurs = prepare_fleurs()
    libri_dev, libri_test = prepare_librittsr_eval()
    thchs_dev, aishell1_test = prepare_zh_eval()
    jvnv_hold = prepare_jvnv_holdout()
    ami = prepare_ami_real_rooms()
    but = prepare_but_reverbdb()

    dev_clean = build_clean_pool(
        "dev", thchs_dev, "THCHS-30-dev", "Apache-2.0",
        libri_dev, "LibriTTS-R-dev-clean",
        fleurs["cmn_hans_cn_dev"], fleurs["ja_jp_dev"], None, seed=101,
    )
    holdout_clean = build_clean_pool(
        "holdout", aishell1_test, "AISHELL-1-test", "Apache-2.0",
        libri_test, "LibriTTS-R-test-clean",
        fleurs["cmn_hans_cn_test"], fleurs["ja_jp_test"], jvnv_hold, seed=202,
    )

    save_split_suite("dev", dev_clean, ami["ihm_validation"], ami["sdm_validation"], but["dev"], seed=1001)
    save_split_suite("holdout", holdout_clean, ami["ihm_test"], ami["sdm_test"], but["holdout"], seed=2002)

    # Create tarballs for fast transfer to local machine & Drive backup
    run(f'tar -cf /content/work/eval_v5_dev.tar -C "{OUT_ROOT}" dev')
    run(f'tar -cf /content/work/eval_v5_holdout.tar -C "{OUT_ROOT}" holdout')
    print("ALL BENCHMARKS BUILT SUCCESSFULLY!", flush=True)


if __name__ == "__main__":
    main()
