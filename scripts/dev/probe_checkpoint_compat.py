"""Probe local bundled files and run real CPU conversion with the shipped Runtime.

Run from the product root. Results and audio belong in an ignored local directory,
for example .local/security-v1c. No downloads, device streams or settings writes.
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import os
from pathlib import Path
import pickletools
import sys
import time
from types import SimpleNamespace
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def fingerprint(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    try:
        name = path.relative_to(ROOT).as_posix()
    except ValueError:
        name = str(path)
    return {"path": name, "bytes": path.stat().st_size,
            "sha256": digest.hexdigest()}


def pickle_globals(path):
    with zipfile.ZipFile(path) as archive:
        return sorted({argument for name in archive.namelist() if name.endswith(".pkl")
                       for opcode, argument, _ in pickletools.genops(archive.read(name))
                       if opcode.name == "GLOBAL"})


def probe(args):
    import numpy as np
    import soundfile as sf
    import torch
    from infer.lib.safe_load import install_checkpoint_policy, safe_hubert_load, safe_torch_load

    os.chdir(ROOT)
    torch.set_num_threads(args.threads)
    install_checkpoint_policy()
    result = {"python": sys.version, "torch": torch.__version__, "device": "cpu",
              "threads": args.threads, "add_safe_globals": hasattr(torch.serialization, "add_safe_globals"),
              "files": []}
    roots = {"hubert": "hubert", "rmvpe": "rmvpe", "pretrained": "pretrained",
             "pretrained_v2": "pretrained_v2", "uvr": "uvr5_weights", "pymss": "pymss"}
    for category, folder in roots.items():
        for path in sorted((ROOT / "assets" / folder).rglob("*")):
            if path.suffix.lower() not in {".pt", ".pth", ".ckpt", ".th", ".bin"}:
                continue
            row = {"category": category, **fingerprint(path)}
            started = time.perf_counter()
            try:
                if path.name == "hubert_base.pt":
                    row["globals"] = pickle_globals(path)
                    models, _, _ = safe_hubert_load([str(path)], suffix="")
                    row["parameters"] = sum(parameter.numel() for parameter in models[0].parameters())
                    del models
                else:
                    state = safe_torch_load(path, map_location="cpu")
                    row["type"] = type(state).__name__
                    row["items"] = len(state)
                    del state
                row["ok"] = True
            except Exception as error:
                row.update(ok=False, error=f"{type(error).__name__}: {error}")
            row["seconds"] = round(time.perf_counter() - started, 6)
            result["files"].append(row)
            print(row["path"], "OK" if row["ok"] else "FAILED", flush=True)
            gc.collect()
    extra = ROOT / "assets/Synthesizer_inputs.pth"
    if extra.is_file():
        row = {"category": "jit_inputs", **fingerprint(extra)}
        try:
            state = safe_torch_load(extra, map_location="cpu")
            row.update(ok=True, type=type(state).__name__, items=len(state))
            del state
        except Exception as error:
            row.update(ok=False, error=f"{type(error).__name__}: {error}")
        result["files"].append(row)

    # Voice isolation uses ONNX, not pickle. Use the product's CPU session loader.
    from tools.voice_isolation import MODEL_DIR, _session
    for name in ("enroll.onnx", "chunk_int8.onnx", "speaker.onnx"):
        path = MODEL_DIR / name
        row = {"category": "voice_isolation_onnx", **fingerprint(path)}
        try:
            session = _session(str(path))
            row.update(ok=True, inputs=[item.name for item in session.get_inputs()])
        except Exception as error:
            row.update(ok=False, error=f"{type(error).__name__}: {error}")
        result["files"].append(row)
    _session.cache_clear()

    args.output.mkdir(parents=True, exist_ok=True)
    source = args.output / "input.wav"
    with sf.SoundFile(str(args.input)) as recording:
        sr = recording.samplerate
        audio = recording.read(round(sr * args.seconds), dtype="float32", always_2d=True)
    sf.write(str(source), audio, sr, subtype="PCM_16")
    result["input"] = fingerprint(source)
    result["voice"] = fingerprint(args.voice)
    conversion = {"ok": False, "pitch": 0, "f0": "rmvpe", "index_rate": 0}
    started = time.perf_counter()
    try:
        from infer.modules.vc.modules import VC
        from configs.infer_windows import infer_window_profile
        # These are the normal CPU geometry values, without Config()'s writes to
        # configs/inuse or its ONNX package switching during a diagnostic probe.
        windows = dict(zip(("x_pad", "x_query", "x_center", "x_max"), infer_window_profile(None, False)))
        config = SimpleNamespace(device="cpu", is_half=False, **windows)
        os.environ["weight_root"] = str(args.voice.parent)
        vc = VC(config)
        vc.get_vc(args.voice.name)
        info, (sr, audio) = vc.vc_single(0, str(source), 0, None, "rmvpe", "", "", 0, 3, 0, 1, 0.33)
        if sr is None or audio is None:
            raise RuntimeError(info)
        output = args.output / f"{args.label}.wav"
        sf.write(str(output), audio, sr, subtype="PCM_16")
        decoded, decoded_sr = sf.read(str(output), dtype="float32")
        conversion.update(ok=True, output=fingerprint(output), sample_rate=decoded_sr,
                          samples=len(decoded), duration=len(decoded) / decoded_sr,
                          finite=bool(np.isfinite(decoded).all()),
                          peak=float(np.max(np.abs(decoded))),
                          rms=float(np.sqrt(np.mean(decoded ** 2))), info=info)
    except Exception as error:
        conversion["error"] = f"{type(error).__name__}: {error}"
    conversion["seconds"] = round(time.perf_counter() - started, 6)
    result["conversion"] = conversion
    result["passed"] = sum(row["ok"] for row in result["files"])
    result["failed"] = len(result["files"]) - result["passed"]
    destination = args.output / f"{args.label}.json"
    destination.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Files: {result['passed']} passed, {result['failed']} failed; conversion: {conversion['ok']}")
    print(destination)
    return 0 if result["failed"] == 0 and conversion["ok"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--voice", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--seconds", type=float, default=3)
    parser.add_argument("--threads", type=int, default=2)
    args = parser.parse_args()
    args.input, args.voice, args.output = args.input.resolve(), args.voice.resolve(), args.output.resolve()
    return probe(args)


if __name__ == "__main__":
    raise SystemExit(main())
