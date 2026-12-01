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

# 注入端名字里的这些词换成录音端对应的词，就是同一条虚拟线的另一头。
_PAIRS = (("input", "output"),)

FLOOR_DB = -90.0
# 电平取最近这段时间里的峰值，读数不至于在字与字的空隙里掉到底。
HOLD_SEC = 1.0


def is_virtual_inject(name: str) -> bool:
    """CABLE Input、VoiceMeeter Input、VAIO3 Input 等虚拟线的注入端。"""
    low = (name or "").lower()
    if "output" in low:
        return False
    if "cable input" in low:
        return True
    if ("voicemeeter" in low or "vaio" in low) and "input" in low:
        return True
    return "vb-audio virtual cable" in low


def paired_capture_name(output_name: str) -> Optional[str]:
    """注入端名字 → 录音端名字的小写形式；不是虚拟线返回 None。"""
    if not is_virtual_inject(output_name):
        return None
    low = output_name.lower()
    for a, b in _PAIRS:
        if a in low:
            return low.replace(a, b, 1)
    return None


def find_capture_index(output_name: str, output_hostapi: Optional[int], devices: list) -> Optional[int]:
    """在设备表里找与注入端配对的录音端，优先同一音频接口。"""
    want = paired_capture_name(output_name)
    if not want:
        return None
    hits = []
    for i, d in enumerate(devices):
        if int(d.get("max_input_channels", 0) or 0) <= 0:
            continue
        name = str(d.get("name") or "").lower()
        # MME 会把长名字截到 31 个字符，两边都按前缀比。
        if name == want or name.startswith(want[:31]) or want.startswith(name[:31]):
            hits.append((int(d.get("index", i)), d.get("hostapi")))
    if not hits:
        return None
    for idx, api in hits:
        if output_hostapi is not None and api == output_hostapi:
            return idx
    return hits[0][0]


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
        stream.start()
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
