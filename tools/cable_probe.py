# -*- coding: utf-8 -*-
"""虚拟声卡输出端的电平检测。

变声输出到 CABLE Input 时，游戏和语音软件从 CABLE Output 收声。这里以共享模式
打开同一条虚拟线的录音端，只读电平，证明「对方那一侧」确实收到了声音。
不写任何数据，打不开就放弃，不影响变声本身。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Optional

import numpy as np

# VoiceMeeter 的三条虚拟线：播放端（注入）和录音端各自的名字开头。
# 新版录音端叫 Voicemeeter Out B1/B2/B3，旧版叫 VoiceMeeter Output / Aux Output / VAIO3 Output。
_VOICEMEETER = (
    ("voicemeeter vaio3 input", ("voicemeeter out b3", "voicemeeter vaio3 output")),
    ("voicemeeter aux input", ("voicemeeter out b2", "voicemeeter aux output")),
    ("voicemeeter input", ("voicemeeter out b1", "voicemeeter output")),
)

FLOOR_DB = -90.0
# 电平取最近这段时间里的峰值，读数不至于在字与字的空隙里掉到底。
HOLD_SEC = 1.0


def is_virtual_inject(name: str) -> bool:
    """CABLE Input、CABLE-A Input、VoiceMeeter Input、VAIO3 Input 等虚拟线的注入端。"""
    low = (name or "").lower()
    if "output" in low:
        return False
    if "cable input" in low or ("vb-audio cable" in low and "input" in low):
        return True
    if ("voicemeeter" in low or "vaio" in low) and "input" in low:
        return True
    return "vb-audio virtual cable" in low


def paired_capture_names(output_name: str) -> list[tuple[str, bool]]:
    """注入端名字 → 可能的录音端名字（小写，按优先顺序）。

    第二项为 True 时它只是名字开头（VoiceMeeter），否则是完整名字。不是虚拟线返回空表。
    """
    if not is_virtual_inject(output_name):
        return []
    low = output_name.lower()
    for inject, captures in _VOICEMEETER:
        if low.startswith(inject):
            return [(c, True) for c in captures]
    if "input" in low:
        return [(low.replace("input", "output", 1), False)]
    return []


def _pick(hits: list[tuple[int, Any]], output_hostapi: Optional[int]) -> Optional[int]:
    """同一音频接口优先；同一接口里有多个候选时不猜，返回 None。"""
    same = [idx for idx, api in hits if output_hostapi is not None and api == output_hostapi]
    if same:
        return same[0] if len(same) == 1 else None
    # 不同接口下的同名设备是同一条线；只要每个接口里都只有一个就取第一个。
    apis = [api for _, api in hits]
    return hits[0][0] if len(apis) == len(set(apis)) else None


def find_capture_index(output_name: str, output_hostapi: Optional[int], devices: list) -> Optional[int]:
    """在设备表里找与注入端配对的录音端。先精确匹配，再匹配 MME 截断的名字。"""
    captures = []
    for i, d in enumerate(devices):
        if int(d.get("max_input_channels", 0) or 0) > 0:
            captures.append((str(d.get("name") or "").lower(), int(d.get("index", i)), d.get("hostapi")))
    for want, is_prefix in paired_capture_names(output_name):
        if is_prefix:
            # 名字开头后面必须是空格或结束，Out B1 不会匹配到 Out B10 之类。
            hits = [(idx, api) for name, idx, api in captures if name == want or name.startswith(want + " ")]
            if hits:
                return _pick(hits, output_hostapi)
            continue
        exact = [(idx, api) for name, idx, api in captures if name == want]
        if exact:
            return _pick(exact, output_hostapi)
        # MME 把长名字截到 31 个字符：只认确实被截断、且与目标前缀一致的名字。
        cut = [
            (idx, api)
            for name, idx, api in captures
            if len(name) == 31 and len(want) > 31 and want.startswith(name)
        ]
        if cut:
            return _pick(cut, output_hostapi)
    return None


class CableProbe:
    """打开录音端的输入流，持续记录电平峰值。"""

    def __init__(self) -> None:
        self._stream: Any = None
        self._lock = threading.Lock()
        self._peaks: list[tuple[float, float]] = []
        self.name = ""

    def open(self, sd: Any, index: int) -> None:
        info = sd.query_devices(index)
        sr = int(float(info.get("default_samplerate") or 48000))
        ch = max(1, min(2, int(info.get("max_input_channels") or 1)))

        def _cb(indata, frames, time_info, status):
            if indata is None or not len(indata):
                return
            peak = float(np.max(np.abs(indata)))
            db = 20.0 * np.log10(peak) if peak > 1e-9 else FLOOR_DB
            now = time.monotonic()
            with self._lock:
                self._peaks.append((now, max(FLOOR_DB, db)))
                cut = now - HOLD_SEC
                while self._peaks and self._peaks[0][0] < cut:
                    self._peaks.pop(0)

        stream = sd.InputStream(
            device=index,
            samplerate=sr,
            channels=ch,
            dtype=np.float32,
            blocksize=max(256, int(sr * 0.05)),
            latency="high",
            callback=_cb,
        )
        try:
            stream.start()
        except Exception:
            stream.close()
            raise
        self._stream = stream
        self.name = str(info.get("name") or "")

    def db(self) -> float:
        """最近一秒内的峰值电平（dBFS）。"""
        now = time.monotonic()
        with self._lock:
            vals = [db for t, db in self._peaks if t >= now - HOLD_SEC]
        return max(vals) if vals else FLOOR_DB

    def close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is None:
            return
        for fn in ("stop", "close"):
            try:
                getattr(stream, fn)()
            except Exception:
                pass
