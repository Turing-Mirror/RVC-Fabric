# -*- coding: utf-8 -*-
"""Near-field voice isolation contracts, shared audio path and local model checks."""

from __future__ import annotations

import ast
import sys
import tempfile
import time
import traceback
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import numpy as np

from tools import voice_isolation as vi


class IdentitySession:
    """Identity 256-sample streaming ONNX session with recurrent cache."""

    def get_inputs(self):
        return [
            types.SimpleNamespace(name="wav_in", shape=(1, vi.HOP)),
            types.SimpleNamespace(name="cache_0_in", shape=(1, 1, 1)),
        ]

    def get_outputs(self):
        return [
            types.SimpleNamespace(name="wav_out", shape=(1, vi.HOP)),
            types.SimpleNamespace(name="cache_0_out", shape=(1, 1, 1)),
        ]

    def run(self, _names, inputs):
        return [inputs["wav_in"].copy(), inputs["cache_0_in"] + 1]


class FeederTests(unittest.TestCase):
    def test_fixed_blocks_have_exact_hop_framing_delay(self):
        for sizes in ([4000] * 40, [160] * 40, [1, 127, 257, 911] * 10):
            with self.subTest(sizes=sizes[:4]):
                feeder = vi.BlockFeeder(vi.Isolator(IdentitySession()))
                x = np.zeros(sum(sizes), dtype=np.float32)
                pulses = np.array([0, 300, len(x) // 2, len(x) - 1024])
                x[pulses] = 1
                out, pos = [], 0
                for n in sizes:
                    y = feeder.feed(x[pos:pos + n])
                    self.assertEqual(y.shape, (n,))
                    self.assertEqual(y.dtype, np.float32)
                    out.append(y)
                    pos += n
                expected = np.concatenate([np.zeros(vi.DELAY), x])[:len(x)]
                np.testing.assert_allclose(np.concatenate(out), expected, atol=1e-6)
                self.assertEqual(feeder.underruns, 0)

    def test_reset_clears_model_cache_and_residual_buffer(self):
        iso = vi.Isolator(IdentitySession())
        iso.push(np.ones(300, dtype=np.float32))
        self.assertGreater(float(iso.cache["cache_0_in"].max()), 0)
        self.assertEqual(len(iso._buf), 300 - vi.HOP)
        iso.reset()
        self.assertEqual(float(iso.cache["cache_0_in"].max()), 0)
        self.assertEqual(len(iso._buf), 0)

    def test_failures_mute_the_whole_block_and_log_once(self):
        for failure in (RuntimeError("inference failed"), np.full(1000, np.nan)):
            stream = Mock()
            if isinstance(failure, Exception):
                stream.push.side_effect = failure
            else:
                stream.push.return_value = failure
            feeder = vi.BlockFeeder(stream)
            with self.assertLogs(vi._LOG, level="ERROR") as logs:
                for _ in range(3):
                    np.testing.assert_array_equal(feeder.feed(np.ones(4000)), np.zeros(4000))
            self.assertEqual(len(logs.output), 1)
            self.assertTrue(feeder.failed)
            self.assertEqual(stream.push.call_count, 1)
            stream.push.side_effect = None
            stream.push.return_value = np.ones(4000, dtype=np.float32)
            feeder.reset()
            self.assertFalse(feeder.failed)
            self.assertEqual(np.count_nonzero(feeder.feed(np.ones(4000))), 4000 - vi.DELAY)

    def test_underflow_is_padded_and_counted(self):
        stream = Mock()
        stream.push.return_value = np.zeros(0, dtype=np.float32)
        feeder = vi.BlockFeeder(stream)
        self.assertEqual(len(feeder.feed(np.ones(800))), 800)
        self.assertEqual(feeder.underruns, 1)
        self.assertEqual(feeder.underrun_samples, 800 - vi.DELAY)


class ModelAssetTests(unittest.TestCase):
    def test_models_ready_requires_nearfield_v5(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(vi, "MODEL_DIR", Path(tmp)):
            self.assertFalse(vi.models_ready())
            (Path(tmp) / vi.MODEL_FILE).touch()
            self.assertTrue(vi.models_ready())


def _handler(name, **globals_):
    """Load an actual GUI worker method without starting GUI/audio devices."""
    source = (ROOT / "gui_v1.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)
    scope = dict(traceback=traceback, flag_vc=False, np=np, time=time)
    scope.update(globals_)
    exec(compile(ast.Module(body=[node], type_ignores=[]), "gui_v1.py", "exec"), scope)
    return scope[name]


class WorkerTests(unittest.TestCase):
    def test_enable_disable_and_missing_model(self):
        engine = types.SimpleNamespace(
            gui_config=types.SimpleNamespace(voice_iso=False), iso=None,
            _worker_write_status=Mock(),
        )
        engine._worker_prepare_voice_iso = types.MethodType(_handler("_worker_prepare_voice_iso"), engine)
        apply = _handler("_worker_apply_hot")
        real_isolator = vi.Isolator
        with patch.object(vi, "models_ready", return_value=True) as ready, \
                patch.object(vi, "Isolator", side_effect=lambda: real_isolator(IdentitySession())) as make:
            apply(engine, {"voice_iso": True})
            first = engine.iso
            self.assertIsInstance(first, vi.BlockFeeder)
            self.assertIsNone(engine.voice_iso_error)
            apply(engine, {"voice_iso": True})
            self.assertIs(engine.iso, first)
            self.assertEqual(make.call_count, 1)
            apply(engine, {"voice_iso": False})
            self.assertIsNone(engine.iso)
            ready.return_value = False
            apply(engine, {"voice_iso": True})
            self.assertIsNone(engine.iso)
            self.assertEqual(engine.voice_iso_error, "model_missing")
            apply(engine, {"voice_iso": False})
            engine._worker_write_status.assert_called_with(voice_iso_error=None)

    def test_model_load_failure_reports_model_missing(self):
        engine = types.SimpleNamespace(
            gui_config=types.SimpleNamespace(voice_iso=True), iso=None,
            _worker_write_status=Mock(),
        )
        with patch.object(vi, "models_ready", return_value=True), \
                patch.object(vi, "Isolator", side_effect=RuntimeError("bad model")), \
                patch.object(traceback, "print_exc"):
            _handler("_worker_prepare_voice_iso")(engine)
        self.assertIsNone(engine.iso)
        engine._worker_write_status.assert_called_with(voice_iso_error="model_missing")


class RealtimeIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import torch
        from tools import realtime_block as rb
        from test_realtime_block import RealtimeEqualsOfflineTests

        RealtimeEqualsOfflineTests.setUpClass()
        cls.reference = RealtimeEqualsOfflineTests()
        cls.torch, cls.rb = torch, rb
        torch.set_num_threads(2)

    def stream(self, sr=48000, **values):
        settings = self.rb.settings_from_config(dict(
            sr_type="sr_device", block_time=0.1, extra_time=0.2, rms_mix_rate=1.0,
            **values,
        ), samplerate=sr)
        return self.rb.OfflineStream(
            self.reference._fake_rvc(), settings,
            types.SimpleNamespace(device=self.torch.device("cpu")),
        )

    def attach(self, stream, feeder):
        stream.iso = feeder
        stream.gui_config.voice_iso = True
        return stream

    def test_iso_feed_uses_only_finalized_samples_and_device_geometry(self):
        for sr in (16000, 40000, 44100, 48000):
            with self.subTest(sr=sr):
                stream = self.stream(sr)
                feeder = Mock()
                feeder.feed.side_effect = lambda x: x.copy()
                self.attach(stream, feeder)
                stream.input_wav_res.fill_(0.1)
                stream.input_wav_res[-160:] = 0.9
                self.assertAlmostEqual(self.rb._iso_feed(stream), 0.1, places=6)
                np.testing.assert_allclose(feeder.feed.call_args.args[0], 0.1)
                self.assertEqual(stream.iso_dev.shape, stream.input_wav.shape)
                self.assertTrue(self.torch.isfinite(stream.iso_dev).all())

    def test_offline_stream_attaches_nearfield_isolator(self):
        isolator = Mock()
        isolator.push.side_effect = lambda x: np.full_like(x, 0.02)
        with patch.object(vi, "models_ready", return_value=True), \
             patch.object(vi, "Isolator", return_value=isolator):
            stream = self.stream(voice_iso=True)
        self.assertIsInstance(stream.iso, vi.BlockFeeder)
        stream.feed(np.full(stream.block_frame, 0.2, dtype=np.float32))
        self.assertEqual(isolator.push.call_count, 1)
        self.assertEqual(len(isolator.push.call_args.args[0]), stream.block_frame_16k)

    def test_gate_history_and_minimum_threshold(self):
        stream = self.stream()
        feeder = Mock()
        self.attach(stream, feeder)
        stream.gui_config.threhold = -100
        feeder.feed.return_value = np.full(stream.block_frame_16k, 0.0005, dtype=np.float32)
        self.assertEqual(self.rb._iso_feed(stream), 0)
        np.testing.assert_allclose(stream.iso_gate_hist, 0.0005)
        stream.gui_config.threhold = -40
        feeder.feed.return_value = np.full(stream.block_frame_16k, 0.02, dtype=np.float32)
        self.assertGreater(self.rb._iso_feed(stream), 0)
        feeder.feed.return_value = np.full(stream.block_frame_16k, 0.0001, dtype=np.float32)
        self.rb._iso_feed(stream)
        self.assertGreater(float(stream.iso_res[-stream.block_frame_16k]), 0)
        self.assertEqual(float(stream.iso_res[-1]), 0)

    def test_reload_clears_old_rings_and_resampler_rounding_is_padded(self):
        stream = self.stream()
        stream.iso_res.fill_(0.8)
        stream.iso_dev.fill_(0.8)
        stream.sola_buffer.fill_(0.8)
        stream.iso_gate_hist.fill(0.8)
        feeder = Mock()
        feeder.feed.side_effect = lambda x: np.full_like(x, 0.0001)
        self.attach(stream, feeder)
        size = stream.block_frame + 2 * stream.zc - 1
        stream.resampler_up = lambda x: self.torch.zeros(size)
        self.assertEqual(self.rb._iso_feed(stream), 0)
        self.assertEqual(float(stream.iso_res.abs().max()), 0)
        self.assertEqual(float(stream.iso_dev.abs().max()), 0)
        self.assertEqual(float(stream.sola_buffer.abs().max()), 0)
        stream.iso = None
        self.assertEqual(self.rb._iso_feed(stream, feeder), 0)

    def test_silence_and_late_blocks_always_advance_isolation(self):
        stream = self.stream(I_noise_reduce=True)
        feeder = Mock()
        feeder.feed.side_effect = lambda x: np.zeros_like(x)
        self.attach(stream, feeder)
        stream.last_infer_ms = 10000
        stream.tg = Mock(side_effect=AssertionError("late denoise must be skipped"))
        for level in (0.0, 0.2, 0.0):
            out = stream.feed(np.full(stream.block_frame, level, dtype=np.float32))
            self.assertFalse(np.any(out))
        self.assertEqual(feeder.feed.call_count, 3)
        self.assertEqual(stream.rvc.calls, 0)
        self.assertEqual(stream._pitch_skip_blocks, 3)

    def test_vc_features_and_envelope_use_the_isolated_rings(self):
        import librosa

        stream = self.stream()
        feeder = Mock()
        feeder.feed.side_effect = lambda x: np.full_like(x, 0.02)
        self.attach(stream, feeder)
        stream.gui_config.rms_mix_rate = 0.5
        original = stream.rvc.infer
        stream.rvc.infer = Mock(wraps=original)
        with patch.object(librosa.feature, "rms", wraps=librosa.feature.rms) as rms:
            out = stream.feed(np.full(stream.block_frame, 0.3, dtype=np.float32))
        self.assertIs(stream.rvc.infer.call_args.args[0], stream.iso_res)
        self.assertEqual(out.shape, (stream.block_frame,))
        envelope = rms.call_args_list[0].kwargs["y"]
        np.testing.assert_array_equal(
            envelope, stream.iso_dev[stream.extra_frame:][:len(envelope)].numpy(),
        )

    def test_fx_and_im_do_not_short_circuit_silent_input(self):
        for function in ("fx", "im"):
            stream = self.stream(I_noise_reduce=True)
            feeder = Mock()
            feeder.feed.side_effect = lambda x: np.full_like(x, 0.02)
            self.attach(stream, feeder)
            stream.function = function
            out = self.rb.process_block(stream, np.zeros(stream.block_frame, dtype=np.float32))
            self.assertIsNotNone(out)
            self.assertEqual(out.shape, (stream.block_frame,))
            self.assertGreater(float(np.max(np.abs(out))), 0)
            self.assertEqual(stream.rvc.calls, 0)

    def test_disabled_switch_is_bit_identical_even_with_a_feeder(self):
        plain, disabled = self.stream(), self.stream()
        disabled.iso = Mock()
        signal = self.reference._signal(plain.samplerate)
        np.testing.assert_array_equal(plain.render(signal), disabled.render(signal))
        disabled.iso.feed.assert_not_called()

    def test_dsp_callback_observes_enable_after_waiting_for_input(self):
        stream = self.stream()
        stream.function = "im"
        feeder = Mock()
        feeder.feed.side_effect = lambda x: np.zeros_like(x)
        stream.in_buf = np.full((stream.block_frame, 1), 0.3, dtype=np.float32)
        stream.out_buf = np.zeros_like(stream.in_buf)
        stream.in_ptr = types.SimpleNamespace(value=0)
        stream.out_ptr = types.SimpleNamespace(value=0)
        stream.in_evt = Mock()

        def enable(**_kwargs):
            self.attach(stream, feeder)
            return True

        stream.in_evt.wait.side_effect = enable
        stream._output_distribution = Mock()
        stream._commit_output = types.MethodType(_handler("_commit_output", flag_vc=True), stream)
        stream._finish_block_timing = Mock()
        stream._apply_out_gain = Mock(side_effect=AssertionError("gain must not run twice"))
        callback = _handler("audio_infer_dsp", flag_vc=True, process_block=self.rb.process_block)
        callback(stream, 2 * stream.block_frame)
        self.assertEqual(feeder.feed.call_count, 1)
        stream._output_distribution.publish.assert_called_once()
        emitted = stream._output_distribution.publish.call_args.args[0]
        self.assertEqual(emitted.shape, (stream.block_frame, 1))
        self.assertFalse(np.any(emitted))


@unittest.skipUnless(vi.models_ready(), "local nearfield_v5.onnx model is missing")
class LocalModelTests(unittest.TestCase):
    def test_offline_stream_with_real_nearfield_model(self):
        import torch
        from tools import realtime_block as rb
        from test_realtime_block import RealtimeEqualsOfflineTests

        RealtimeEqualsOfflineTests.setUpClass()
        fake_rvc = RealtimeEqualsOfflineTests()._fake_rvc()
        settings = rb.settings_from_config(dict(
            voice_iso=True, block_time=0.25, extra_time=0.2, rms_mix_rate=0.5,
        ))
        stream = rb.OfflineStream(fake_rvc, settings, types.SimpleNamespace(device=torch.device("cpu")))
        self.assertIsInstance(stream.iso, vi.BlockFeeder)
        self.assertEqual(stream.iso.isolator.session.get_providers(), ["CPUExecutionProvider"])
        t = np.arange(stream.samplerate, dtype=np.float32) / stream.samplerate
        x = (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
        y = stream.render(x)
        self.assertEqual(y.shape, x.shape)
        self.assertTrue(np.isfinite(y).all())
        self.assertGreater(fake_rvc.calls, 0)
        self.assertEqual(stream.iso.underruns, 0)


if __name__ == "__main__":
    unittest.main()
