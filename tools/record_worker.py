# -*- coding: utf-8 -*-
"""STS 输入目录实时录音，兼设置页的麦克风测试。

用 Runtime 里的 sounddevice 打开设置页同一个输入设备，把人声写成 wav，
存到语音转换的输入文件夹。不是变声，也不占 GPU。

`probe` 模式只开设备读电平，**不写任何文件** —— 那是「测一下麦有没有声」，
用户没打算留下一个录音，往他的输入目录里扔个 wav 是多做事。

用法::

    Runtime\\python.exe tools/record_worker.py <请求.json>

请求::

    {
      "output": "绝对路径.wav",
      "device": "设置里的输入设备名（可截断）",
      "hostapi": "MME",
      "stop_file": "出现此文件则停",
      "max_sec": 1800,
      "probe": false
    }

stdout 每行一条 JSON::

    {"phase":"start","device":"...","sr":44100,"message":"..."}
    {"phase":"level","db":-18.2,"peak":-9.4,"sec":1.25}
    {"phase":"done","file":"...","sec":12.0}
    {"phase":"error","message":"...","code":"busy"}

`code` 是给壳做多语言用的稳定标识，`message` 是中文兜底（旧壳和日志读）。
"""

from __future__ import annotations

import contextlib
import json
import math
import sys
import time
import traceback
import wave
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools import msg_codes as mc

AUDIO_EXT = {".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aac", ".wma", ".opus"}
DEFAULT_MAX_SEC = 30 * 60
BLOCK = 1024
_CONTEXT = {}


def _ensure_stdio_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def emit(**kw) -> None:
    if kw.get("phase") == "error":
        # 异常本身放在最前面：traceback 很长，求助时贴出来的文字常被截断，
        # 留下的只有开头几行调用栈，真正的错误在最后一行。
        exc = sys.exc_info()[1]
        kw["detail"] = (
            f"{type(exc).__name__}: {exc}\n\n{traceback.format_exc()}" if exc is not None
            else kw.get("message", "")
        )
        kw["os_error"] = getattr(sys.exc_info()[1], "winerror", None)
        kw["context"] = dict(_CONTEXT)
    line = json.dumps(kw, ensure_ascii=False) + "\n"
    try:
        sys.stdout.write(line)
        sys.stdout.flush()
    except (OSError, UnicodeEncodeError):
        try:
            sys.stdout.buffer.write(line.encode("utf-8", errors="replace"))
            sys.stdout.buffer.flush()
        except Exception:
            pass


def resolve_device_name(name: str, names: list[str]) -> str | None:
    """Exact or prefix match. Saved names are often truncated by UI/JSON."""
    if not name or not names:
        return None
    if name in names:
        return name
    for n in names:
        if n.startswith(name) or name.startswith(n[: max(8, len(name) - 2)]):
            return n
    head = name[:24].lower()
    for n in names:
        if n[:24].lower() == head or head in n.lower():
            return n
    return None


def list_input_devices(hostapi_name: str = "", strict: bool = False) -> list[tuple[object, str]]:
    """[(index, name), ...] for capture devices, optionally filtered by hostapi.

    Index 的取法跟 gui_v1.update_devices 一致：优先 d["index"]，没有就用名字。
    `strict` 时只列这个 hostapi 的设备，找不到就返回空列表，不放宽。
    """
    from tools.audio_backend import load_sounddevice, filter_devices
    sd = load_sounddevice()

    sd._initialize()
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    devices = filter_devices(devices, hostapis)
    for hostapi in hostapis:
        hname = str(hostapi.get("name") or "")
        for device_idx in hostapi.get("devices") or []:
            try:
                devices[device_idx]["hostapi_name"] = hname
            except Exception:
                pass

    want = (hostapi_name or "").strip()
    out: list[tuple[object, str]] = []
    for d in devices:
        if int(d.get("max_input_channels") or 0) <= 0:
            continue
        if want and d.get("hostapi_name") != want:
            continue
        idx = d["index"] if "index" in d else d.get("name")
        out.append((idx, str(d.get("name") or "")))
    if not out and want and not strict:
        # Hostapi 对不上就放宽，总比打不开麦好。
        return list_input_devices("")
    return out


#: 选中的接口打不开时，按这个顺序换同一个麦克风的其他接口再试。
FALLBACK_HOSTAPIS = ("Windows WASAPI", "MME", "Windows DirectSound")


def fallback_devices(name: str, hostapi_name: str) -> list[tuple[object, str, str]]:
    """同一个麦克风在其他音频接口下的 [(index, name, hostapi), ...]。

    同一支麦在 MME、WASAPI、DirectSound 下各有一个条目。某个接口因为驱动、
    独占或采样率打不开时，另一个接口往往能正常录音。
    """
    if not name:
        return []
    out = []
    for host in FALLBACK_HOSTAPIS:
        if host == hostapi_name:
            continue
        try:
            pairs = list_input_devices(host, strict=True)
        except Exception:
            continue
        resolved = resolve_device_name(name, [n for _, n in pairs])
        if resolved is None:
            continue
        for idx, n in pairs:
            if n == resolved:
                out.append((idx, n, host))
                break
    return out


def open_kwargs(sd, idx, base: dict) -> dict:
    """这个设备的打开参数：单声道，采样率取设备自己的默认值。"""
    kwargs = dict(base)
    if idx is not None:
        kwargs["device"] = idx
    try:
        info = sd.query_devices(idx if idx is not None else None, "input")
        kwargs["samplerate"] = int(info.get("default_samplerate") or 44100)
    except Exception:
        kwargs["samplerate"] = 44100
    return kwargs


def first_openable(sd, candidates: list[tuple[dict, str, str]]) -> tuple[dict, str, str]:
    """按顺序试着打开，返回第一个能打开的 (kwargs, 设备名, 接口名)。

    都打不开时抛出第一个候选（用户选的那个）的异常：报告里要的是用户
    选中的设备为什么打不开，而不是最后一个备选为什么打不开。
    """
    first_error = None
    for kwargs, name, host in candidates:
        try:
            with sd.InputStream(**kwargs):
                pass
            return kwargs, name, host
        except Exception as e:
            if first_error is None:
                first_error = e
            print(f"[record] open failed on {host or 'default'} / {name or 'default'}: {e}", file=sys.stderr)
    raise first_error


def pick_device(name: str, hostapi_name: str = "") -> tuple[object | None, str]:
    """Return (device_index, resolved_name). index is None → default device."""
    pairs = list_input_devices(hostapi_name)
    names = [n for _, n in pairs]
    resolved = resolve_device_name((name or "").strip(), names)
    if resolved is None:
        if not (name or "").strip():
            return None, ""
        # 再扫一遍全部 hostapi
        if hostapi_name:
            pairs = list_input_devices("")
            names = [n for _, n in pairs]
            resolved = resolve_device_name(name.strip(), names)
        if resolved is None:
            return None, ""
    for idx, n in pairs:
        if n == resolved:
            return idx, n
    return None, resolved


def rms_db(samples) -> float:
    """RMS 电平（dBFS）。

    录音时每秒调十几次、每次一整块 1024 帧，纯 Python 逐帧平方是白扔的开销，
    有 numpy 就走向量化。单元测试传的是普通 list，留一条回退路。
    """
    _CONTEXT["operation"] = "dependency_import"
    try:
        import numpy as np

        arr = np.asarray(samples, dtype=np.float64).reshape(-1)
        if arr.size == 0:
            return -90.0
        rms = float(np.sqrt(np.mean(arr * arr)))
    except Exception:
        vals = [float(x) for x in samples]
        if not vals:
            return -90.0
        rms = math.sqrt(sum(v * v for v in vals) / len(vals))
    if rms < 1e-9:
        return -90.0
    return 20.0 * math.log10(rms)


def peak_db(samples) -> float:
    """峰值电平（dBFS）。

    RMS 是平均能量，说话的瞬间峰值比它高 10 dB 以上是常事。判断「这只麦到底
    有没有在收声」看峰值更准 —— 只看 RMS 的话，用户正常音量说一句话也可能
    停在 -40 dB 上，读起来像没声音。
    """
    try:
        import numpy as np

        arr = np.asarray(samples, dtype=np.float64).reshape(-1)
        if arr.size == 0:
            return -90.0
        peak = float(np.max(np.abs(arr)))
    except Exception:
        vals = [abs(float(x)) for x in samples]
        if not vals:
            return -90.0
        peak = max(vals)
    if peak < 1e-9:
        return -90.0
    return 20.0 * math.log10(peak)


def _open_error_code(exc: BaseException) -> str:
    """打不开设备 → 稳定标识。壳按标识出多语言文案。"""
    # A host/PortAudio error does not prove another process owns the device.
    # Preserve the exception; the shared Rust diagnoser distinguishes the causes.
    return "open"


def _friendly_open_error(exc: BaseException) -> str:
    return str(exc) or type(exc).__name__


def record(req: dict) -> int:
    _CONTEXT.clear()
    out = str(req.get("output") or "").strip()
    stop_file = Path(str(req.get("stop_file") or "").strip())
    device_name = str(req.get("device") or "").strip()
    hostapi = str(req.get("hostapi") or "").strip()
    probe = bool(req.get("probe"))
    try:
        max_sec = float(req.get("max_sec") or DEFAULT_MAX_SEC)
    except (TypeError, ValueError):
        max_sec = float(DEFAULT_MAX_SEC)
    max_sec = max(1.0, min(max_sec, float(DEFAULT_MAX_SEC)))

    dest = None
    if not probe:
        if not out:
            emit(phase="error", code="nopath", **mc.msg_fields(mc.RECORD_NO_OUTPUT))
            return 2
        dest = Path(out)
        _CONTEXT["operation"] = "file_write"
        dest.parent.mkdir(parents=True, exist_ok=True)

    try:
        import numpy as np
        from tools.audio_backend import load_sounddevice
        sd = load_sounddevice()
    except Exception as e:
        emit(phase="error", code="nolib", **mc.msg_fields(mc.RECORD_COMPONENT_UNAVAILABLE, {"error": e}))
        return 1

    _CONTEXT["operation"] = "device_open"
    try:
        idx, resolved = pick_device(device_name, hostapi)
    except Exception as e:
        emit(phase="error", code="enum", **mc.msg_fields(mc.RECORD_ENUM_FAILED, {"error": e}))
        return 1

    if device_name and not resolved:
        emit(phase="error", code="notfound", **mc.msg_fields(mc.RECORD_DEVICE_MISSING, {"device": device_name}))
        return 1

    # 始终按单声道开；多声道设备由 PortAudio 自己降混。
    base: dict = {"channels": 1, "dtype": "float32", "blocksize": BLOCK}
    kwargs = open_kwargs(sd, idx, base)
    _CONTEXT.update(device_names=[resolved or device_name], sample_rate=int(kwargs["samplerate"]))
    candidates = [(kwargs, resolved, hostapi)]
    for alt_idx, alt_name, alt_host in fallback_devices(resolved, hostapi):
        candidates.append((open_kwargs(sd, alt_idx, base), alt_name, alt_host))
    try:
        kwargs, resolved, used_host = first_openable(sd, candidates)
    except Exception as e:
        traceback.print_exc()
        emit(phase="error", message=_friendly_open_error(e), code=_open_error_code(e))
        return 1
    if used_host != hostapi:
        print(f"[record] opened {resolved} through {used_host} instead of {hostapi or 'default'}", file=sys.stderr)
        _CONTEXT["fallback_hostapi"] = used_host
    _CONTEXT.update(device_names=[resolved or device_name], sample_rate=int(kwargs["samplerate"]))
    label = resolved or device_name or ""
    code = (mc.RECORD_TESTING if probe else mc.RECORD_RECORDING) if label else (
        mc.RECORD_TESTING_DEFAULT if probe else mc.RECORD_RECORDING_DEFAULT
    )
    emit(
        phase="start",
        device=label,
        sr=int(kwargs["samplerate"]),
        **mc.msg_fields(code, {"device": label}),
    )

    frames = 0
    top = -90.0
    t0 = time.monotonic()
    last_emit = 0.0
    try:
        # `probe` 不落盘：contextlib.nullcontext 让下面那段循环两种模式共用一份，
        # 不用为了少写一个 wav 头再抄一遍读流的逻辑。
        _CONTEXT["operation"] = "file_write" if not probe else "device_open"
        writer = (
            contextlib.nullcontext() if probe else wave.open(str(dest), "wb")
        )
        _CONTEXT["operation"] = "device_open"
        with sd.InputStream(**kwargs) as stream, writer as wf:
            if wf is not None:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(int(kwargs["samplerate"]))
            while True:
                if stop_file.exists():
                    break
                elapsed = time.monotonic() - t0
                if elapsed >= max_sec:
                    break
                block, _overflow = stream.read(BLOCK)
                mono = np.asarray(block, dtype=np.float32)
                if mono.ndim > 1:
                    mono = mono.mean(axis=1)
                if wf is not None:
                    pcm = np.clip(mono * 32767.0, -32768, 32767).astype(np.int16)
                    _CONTEXT["operation"] = "file_write"
                    wf.writeframes(pcm.tobytes())
                    _CONTEXT["operation"] = "device_open"
                frames += int(mono.shape[0])
                pk = peak_db(mono)
                if pk > top:
                    top = pk
                now = time.monotonic()
                if now - last_emit >= 0.08:
                    last_emit = now
                    emit(
                        phase="level",
                        db=round(rms_db(mono), 1),
                        peak=round(pk, 1),
                        sec=round(now - t0, 2),
                    )
    except Exception as e:
        traceback.print_exc()
        emit(phase="error", message=_friendly_open_error(e), code=_open_error_code(e))
        return 1

    sec = frames / float(kwargs["samplerate"] or 1)
    if probe:
        # 测试没有「失败」这一说：一个字节都没读到才算打不开，读到了但全是
        # 静音是**结果**，得让壳照实说「没听到声音」，而不是报错。
        if frames <= 0:
            emit(phase="error", code="silent", **mc.msg_fields(mc.RECORD_NO_INPUT))
            return 1
        emit(phase="done", peak=round(top, 1), sec=round(sec, 2), device=label)
        return 0

    if frames <= 0:
        try:
            if dest is not None:
                dest.unlink(missing_ok=True)
        except OSError:
            pass
        emit(phase="error", code="silent", **mc.msg_fields(mc.RECORD_EMPTY))
        return 1

    emit(phase="done", file=str(dest), sec=round(sec, 2), device=label)
    return 0


def main(argv: list[str]) -> int:
    _ensure_stdio_utf8()
    if len(argv) < 2:
        emit(phase="error", **mc.msg_fields(mc.RECORD_NO_REQUEST))
        return 2
    try:
        req = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    except Exception as e:
        emit(phase="error", **mc.msg_fields(mc.RECORD_BAD_REQUEST, {"error": e}))
        return 2
    return record(req)


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv))
    except SystemExit:
        raise
    except Exception as e:
        traceback.print_exc()
        emit(phase="error", message=str(e))
        raise SystemExit(1)
