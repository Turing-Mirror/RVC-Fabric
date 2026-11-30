# -*- coding: utf-8 -*-
"""Unit tests for STS record_worker helpers (no microphone required)."""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from unittest import mock  # noqa: E402

import tools.record_worker as rw  # noqa: E402
from tools.record_worker import (  # noqa: E402
    _open_error_code,
    first_openable,
    peak_db,
    resolve_device_name,
    rms_db,
)


class ResolveDeviceNameTests(unittest.TestCase):
    NAMES = [
        "麦克风 (Realtek High Definition Audio)",
        "立体声混音 (Realtek High Definition Audio)",
        "CABLE Output (VB-Audio Virtual Cable)",
    ]

    def test_exact(self):
        self.assertEqual(
            resolve_device_name(self.NAMES[0], self.NAMES),
            self.NAMES[0],
        )

    def test_truncated_saved_name(self):
        # app_config 里经常是被截断的 MME 名
        got = resolve_device_name("麦克风 (Realtek High Definition Au", self.NAMES)
        self.assertEqual(got, self.NAMES[0])

    def test_empty_or_missing(self):
        self.assertIsNone(resolve_device_name("", self.NAMES))
        self.assertIsNone(resolve_device_name("不存在的设备", self.NAMES))
        self.assertIsNone(resolve_device_name("麦克风", []))


class RmsDbTests(unittest.TestCase):
    def test_silence_is_floor(self):
        self.assertLessEqual(rms_db([0.0] * 64), -80.0)

    def test_full_scale_near_zero(self):
        db = rms_db([1.0] * 64)
        self.assertGreater(db, -0.1)
        self.assertLessEqual(db, 0.1)

    def test_half_scale(self):
        db = rms_db([0.5] * 128)
        self.assertTrue(math.isfinite(db))
        self.assertAlmostEqual(db, 20.0 * math.log10(0.5), places=4)


class PeakDbTests(unittest.TestCase):
    """麦克风测试判「有没有听到」看的是峰值，不是 RMS。"""

    def test_silence_is_floor(self):
        self.assertLessEqual(peak_db([0.0] * 64), -80.0)

    def test_full_scale_is_zero(self):
        self.assertAlmostEqual(peak_db([0.0, -1.0, 0.0]), 0.0, places=4)

    def test_peak_ignores_sign(self):
        self.assertAlmostEqual(peak_db([-0.5, 0.1]), peak_db([0.5, 0.1]), places=6)

    def test_a_single_loud_sample_lifts_the_peak_but_not_the_rms(self):
        # 说话是断续的：一整块里只有几个采样是响的。只看 RMS 的话，正常音量
        # 说一句话会停在 -40 dB 左右，读起来像「没听到」。
        block = [0.0] * 1023 + [0.8]
        self.assertGreater(peak_db(block), -2.0)
        self.assertLess(rms_db(block), -30.0)


class OpenErrorCodeTests(unittest.TestCase):
    """设备被占用要能跟其他打不开的原因分开 —— 前者的解法是「先停变声」。"""

    def test_portaudio_does_not_claim_device_is_busy(self):
        for text in (
            "Error opening InputStream: Unanticipated host error",
            "PortAudio Error: Device unavailable",
            "Invalid device",
        ):
            self.assertEqual(_open_error_code(RuntimeError(text)), "open", text)

    def test_anything_else_is_generic(self):
        self.assertEqual(_open_error_code(ValueError("boom")), "open")


class FakeStream:
    def __init__(self, sd, **kwargs):
        self.kwargs = kwargs
        sd.opened.append(kwargs.get("device"))
        if kwargs.get("device") in sd.broken:
            raise RuntimeError(f"Error opening InputStream: Unanticipated host error [{kwargs.get('device')}]")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeSd:
    def __init__(self, broken):
        self.broken = set(broken)
        self.opened = []

    def InputStream(self, **kwargs):
        return FakeStream(self, **kwargs)


class FallbackOpenTests(unittest.TestCase):
    """选中的接口打不开时换同一支麦的其他接口；都打不开时报用户选的那个。"""

    def test_the_selected_device_opens_first(self):
        sd = FakeSd(broken=[])
        kwargs, name, host = first_openable(sd, [({"device": 1}, "Mic", "MME"), ({"device": 7}, "Mic", "Windows WASAPI")])
        self.assertEqual((kwargs["device"], host), (1, "MME"))
        self.assertEqual(sd.opened, [1])

    def test_another_hostapi_is_used_when_the_selected_one_fails(self):
        sd = FakeSd(broken=[1])
        kwargs, name, host = first_openable(sd, [({"device": 1}, "Mic", "MME"), ({"device": 7}, "Mic", "Windows WASAPI")])
        self.assertEqual((kwargs["device"], host), (7, "Windows WASAPI"))

    def test_the_selected_device_error_is_reported(self):
        sd = FakeSd(broken=[1, 7])
        with self.assertRaisesRegex(RuntimeError, r"\[1\]"):
            first_openable(sd, [({"device": 1}, "Mic", "MME"), ({"device": 7}, "Mic", "Windows WASAPI")])

    def test_fallback_devices_skip_the_selected_hostapi(self):
        listing = {
            "Windows WASAPI": [(7, "Microphone (USB Audio)")],
            "MME": [(1, "Microphone (USB Audio)")],
            "Windows DirectSound": [(12, "Speakers")],
        }
        with mock.patch.object(rw, "list_input_devices", lambda host, strict=False: listing[host]):
            self.assertEqual(rw.fallback_devices("Microphone (USB Audio)", "MME"),
                             [(7, "Microphone (USB Audio)", "Windows WASAPI")])
            self.assertEqual(rw.fallback_devices("", "MME"), [])


if __name__ == "__main__":
    unittest.main()
