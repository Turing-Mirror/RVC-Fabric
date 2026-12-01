"""下载训练数据并统一成 16 kHz 单声道 FLAC。

数据处理在本机磁盘（`--out`）进行；每个数据集处理完打成一个 tar 存到持久目录
（`--archive`，Colab 上是 Google Drive）。下次会话先找存档，有就直接解开，不再下载。

只使用允许商业用途的数据（许可证核查见 docs/research/nearfield-data-brief.md）。
每个数据集处理完写一个完成标记，中断后重跑会跳过已完成的部分。

用法：python prepare.py --out /content/data --archive /content/drive/MyDrive/nearfield/data --work /content/work
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import os
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path

SR = 16000

# 名称：下载地址、压缩包内要取的子目录（相对解压根目录的前缀，None 表示全部）、用途
SOURCES = {
    "aishell3": dict(
        urls=["https://www.openslr.org/resources/93/data_aishell3.tgz"],
        include=["train/wav/", "test/wav/"],
        kind="speech",
        license="Apache-2.0",
    ),
    "vctk": dict(
        urls=[[
            "https://datashare.ed.ac.uk/server/api/core/bitstreams/535f4286-e54c-4038-838c-a02285e32cb2/content",
            "https://huggingface.co/datasets/duanyu027/vctk_0.92/resolve/main/DS_10283_3443.zip",
        ]],
        include=["wav48_silence_trimmed/"],
        only_suffix="_mic1.flac",
        kind="speech",
        license="CC-BY-4.0",
        archive="zip",
    ),
    "librittsr": dict(
        urls=["https://www.openslr.org/resources/141/train_clean_100.tar.gz"],
        include=None,
        kind="speech",
        license="CC-BY-4.0",
    ),
    "musan_noise": dict(
        urls=["https://www.openslr.org/resources/17/musan.tar.gz"],
        include=["musan/noise/", "musan/music/"],
        kind="noise",
        license="CC-BY-4.0 (per-file attribution in musan/*/LICENSE)",
    ),
    "dns_freesound": dict(
        urls=[
            "https://dnschallengepublic.blob.core.windows.net/dns5archive/V5_training_dataset/noise_fullband/datasets_fullband.noise_fullband.freesound_000.tar.bz2",
            "https://dnschallengepublic.blob.core.windows.net/dns5archive/V5_training_dataset/noise_fullband/datasets_fullband.noise_fullband.freesound_001.tar.bz2",
        ],
        include=None,
        kind="noise",
        license="CC0-1.0",
    ),
}

AUDIO = (".wav", ".flac", ".WAV", ".FLAC")


def download(url_or_mirrors, dest: Path) -> Path:
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    mirrors = [url_or_mirrors] if isinstance(url_or_mirrors, str) else list(url_or_mirrors)
    part = dest.with_suffix(dest.suffix + ".part")
    last_err = None
    for url in mirrors:
        try:
            subprocess.run(["aria2c", "-x8", "-s8", "-c", "-q", "-d", str(dest.parent), "-o", part.name, url], check=True)
            part.rename(dest)
            return dest
        except subprocess.CalledProcessError as e:
            last_err = e
            for stale in (part, Path(str(part) + ".aria2")):
                stale.unlink(missing_ok=True)
            print(f"[download] failed ({e.returncode}) for {url}, trying next mirror", flush=True)
    raise last_err


def wanted(name: str, spec: dict) -> bool:
    if not name.endswith(AUDIO):
        return False
    inc = spec.get("include")
    if inc and not any(f"/{p}" in f"/{name}" or name.startswith(p) for p in inc):
        return False
    suf = spec.get("only_suffix")
    return not suf or name.endswith(suf)


def _extract_zip(z: zipfile.ZipFile, spec: dict, raw: Path) -> int:
    count = 0
    for n in z.namelist():
        if wanted(n, spec):
            z.extract(n, raw)
            count += 1
    if count == 0:
        for n in z.namelist():
            if n.lower().endswith(".zip"):
                inner_path = Path(z.extract(n, raw))
                try:
                    with zipfile.ZipFile(inner_path) as inner_z:
                        count += _extract_zip(inner_z, spec, raw)
                finally:
                    inner_path.unlink(missing_ok=True)
    return count


def extract(archive: Path, spec: dict, raw: Path) -> None:
    if spec.get("archive") == "zip" or zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            _extract_zip(z, spec, raw)
    else:
        with tarfile.open(archive) as t:
            for m in t:
                if m.isfile() and wanted(m.name, spec):
                    t.extract(m, raw, filter="data")


def convert(src: Path, dst: Path) -> None:
    if dst.exists():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp.flac")
    subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(src), "-ac", "1", "-ar", str(SR),
         "-sample_fmt", "s16", str(tmp)],
        check=True,
    )
    tmp.rename(dst)


def prepare(name: str, spec: dict, out: Path, work: Path, archive_dir: Path, workers: int) -> None:
    done = out / name / ".done"
    if done.exists():
        print(f"[{name}] already prepared", flush=True)
        return
    stored = archive_dir / f"{name}.tar"
    if stored.exists():
        print(f"[{name}] restoring from {stored}", flush=True)
        with tarfile.open(stored) as t:
            t.extractall(out, filter="data")
        return
    raw = work / "raw" / name
    for i, url in enumerate(spec["urls"]):
        archive = download(url, work / "dl" / f"{name}_{i}")
        print(f"[{name}] extracting {archive.name}", flush=True)
        extract(archive, spec, raw)
        archive.unlink()
    files = [p for p in raw.rglob("*") if p.suffix in AUDIO]
    print(f"[{name}] converting {len(files)} files", flush=True)
    with cf.ThreadPoolExecutor(workers) as ex:
        list(ex.map(lambda p: convert(p, out / name / p.relative_to(raw).with_suffix(".flac")), files))
    flat_urls = [u if isinstance(u, str) else u[0] for u in spec["urls"]]
    (out / name / "LICENSE.txt").write_text(f"{name}: {spec['license']}\nsource: {', '.join(flat_urls)}\n")
    shutil.rmtree(raw, ignore_errors=True)
    done.write_text("ok")
    archive_dir.mkdir(parents=True, exist_ok=True)
    tmp = work / f"{name}.tar"
    with tarfile.open(tmp, "w") as t:
        t.add(out / name, arcname=name)
    shutil.copyfile(tmp, stored)
    tmp.unlink()
    print(f"[{name}] done, stored {stored}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--work", default="/content/work")
    ap.add_argument("--archive", required=True)
    ap.add_argument("--only", nargs="*", default=list(SOURCES))
    ap.add_argument("--workers", type=int, default=os.cpu_count() or 4)
    a = ap.parse_args()
    out, work = Path(a.out), Path(a.work)
    (work / "dl").mkdir(parents=True, exist_ok=True)
    for name in a.only:
        prepare(name, SOURCES[name], out, work, Path(a.archive), a.workers)


if __name__ == "__main__":
    main()
