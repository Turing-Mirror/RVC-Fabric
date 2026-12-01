"""Run output isolation and the actual RVC/DSP/silence dispatch handlers."""
import ast
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from tools.output_distribution import OutputDistributor


def handler(name, **scope):
    tree = ast.parse(Path("gui_v1.py").read_text(encoding="utf-8"))
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)
    namespace = dict(np=np, time=time, flag_vc=True, **scope)
    exec(compile(ast.Module(body=[node], type_ignores=[]), "gui_v1.py", "exec"), namespace)
    return namespace[name]


class OutputDistributionTests(unittest.TestCase):
    def test_blocked_destination_does_not_block_inference_or_fast_destination(self):
        entered, release, received = threading.Event(), threading.Event(), threading.Event()
        def slow(block):
            entered.set()
            release.wait(3)
        dispatcher = OutputDistributor({"slow": slow, "fast": lambda block: received.set()}, capacity=2)
        try:
            dispatcher.publish(np.ones((960, 1)))
            self.assertTrue(entered.wait(1))
            self.assertTrue(received.wait(1))
            started = time.perf_counter()
            for _ in range(500):
                dispatcher.publish(np.ones((960, 1)))
            self.assertLess(time.perf_counter() - started, 0.5)
            self.assertLessEqual(dispatcher.destinations[0].queue.qsize(), 2)
            self.assertGreater(dispatcher.destinations[0].dropped, 0)
        finally:
            release.set()
            dispatcher.close()

    def test_failed_destination_is_isolated_and_does_not_mutate_the_shared_block(self):
        received = threading.Event()
        def broken(block):
            block[0, 0] = 12
        dispatcher = OutputDistributor({"broken": broken, "fast": lambda block: received.set()})
        try:
            dispatcher.publish(np.ones((960, 1)))
            self.assertTrue(received.wait(1))
            self.assertTrue(dispatcher.destinations[0].stopped.wait(1))
            self.assertIsInstance(dispatcher.destinations[0].error, ValueError)
            received.clear()
            dispatcher.publish(np.ones((960, 1)))
            self.assertTrue(received.wait(1))
        finally:
            dispatcher.close()

    def test_pcm_bridge_does_not_require_an_output_device(self):
        from unittest.mock import Mock
        sd = SimpleNamespace(default=SimpleNamespace(device=[-1, -1]),
                             query_devices=Mock(return_value={"max_input_channels": 1}))
        engine = SimpleNamespace(
            input_devices=["mic"], input_devices_indices=[3],
            output_devices=[], output_devices_indices=[],
            gui_config=SimpleNamespace(), _pcm_bridge_name="bridge",
            _resolve_device_name=lambda name, names: name if name in names else None,
        )
        configure = handler("set_devices", sd=sd, printt=lambda *args: None)
        configure(engine, "mic", "")
        self.assertEqual(sd.default.device, [3, -1])
        self.assertEqual(handler("get_device_channels", sd=sd)(engine), 1)
        sd.query_devices.assert_called_once_with(device=3)
        engine._pcm_bridge_name = ""
        with self.assertRaises(ValueError):
            configure(engine, "mic", "")


    def test_silence_uses_the_same_commit_as_rvc_and_dsp(self):
        seen = []
        engine = SimpleNamespace(
            gui_config=SimpleNamespace(channels=1), block_frame=960,
            _output_distribution=SimpleNamespace(publish=lambda samples: seen.append(samples)),
            _finish_block_timing=lambda started: None,
        )
        commit = handler("_commit_output")
        engine._commit_output = lambda samples, size: commit(engine, samples, size)
        handler("_emit_silence")(engine, 1920, time.perf_counter())
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].shape, (960, 1))
        self.assertTrue(np.all(seen[0] == 0))
        # Execute the output tail from each actual inference function. This keeps
        # the test independent of torch/model loading while exercising the wiring.
        tree = ast.parse(Path("gui_v1.py").read_text(encoding="utf-8"))
        for name in ("audio_infer", "audio_infer_dsp"):
            function = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)
            calls = [n for n in function.body if isinstance(n, ast.Expr) and
                     isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Attribute) and
                     n.value.func.attr == "_commit_output"]
            self.assertEqual(len(calls), 1, name)
            exec(compile(ast.Module(body=calls, type_ignores=[]), "gui_v1.py", "exec"),
                 {"self": engine, "outdata": np.full((960, 1), 0.25), "buf_size": 1920})
        self.assertEqual(len(seen), 3)


if __name__ == "__main__":
    unittest.main()
