"""Check the real normalization layers against the native newer Torch operation."""
import ast
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def norm_class(relative):
    import torch
    # Load the actual class independently of optional model/download packages.
    tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
    node = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "RMSNorm")
    namespace = {"torch": torch, "nn": torch.nn, "Module": torch.nn.Module, "F": torch.nn.functional}
    exec(compile(ast.Module(body=[node], type_ignores=[]), relative, "exec"), namespace)
    return namespace["RMSNorm"]


@unittest.skipUnless(importlib.util.find_spec("torch"), "requires real PyTorch")
class SeparationRuntimeCompatibilityTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("numpy"), "requires numpy")
    def test_vr_cpu_batches_disable_outer_amp_without_unsupported_half_dtype(self):
        import numpy as np
        import torch
        relative = "tools/pymss/modules/vocal_remover/vr_separator.py"
        tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
        klass = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "VRSeparator")
        method = next(node for node in klass.body if isinstance(node, ast.FunctionDef) and node.name == "inference_vr")
        execute = next(node for node in method.body if isinstance(node, ast.FunctionDef) and node.name == "execute")
        enabled = []

        def predict(value):
            enabled.append(torch.is_autocast_cpu_enabled())
            return value * 0.5

        model = SimpleNamespace(offset=0, predict_mask=predict)
        separator = SimpleNamespace(model_run=model, window_size=4, batch_size=1, debug=False,
                                    progress_callback=None, use_channels_last=False, use_amp=True,
                                    _use_mlx_full_forward=lambda device: False)
        namespace = {"np": np, "torch": torch, "self": separator, "device": "cpu"}
        exec(compile(ast.Module(body=[execute], type_ignores=[]), relative, "exec"), namespace)
        value = np.ones((2, 3, 8), dtype=np.float32)
        with torch.amp.autocast("cpu", dtype=torch.bfloat16):
            actual = namespace["execute"](value, 4)
        self.assertEqual(enabled, [False, False])
        torch.testing.assert_close(actual, torch.from_numpy(value) * 0.5)

    def test_apollo_inference_works_when_fused_rms_norm_is_absent(self):
        import torch
        norm = norm_class("tools/pymss_core/modules/look2hear/apollo.py")(3).eval()
        value = torch.tensor([[[1., 0.], [2., 0.], [3., 0.]]])
        reference = value / torch.sqrt(value.square().mean(1, keepdim=True) + norm.eps)
        with patch.dict(torch.nn.functional.__dict__):
            torch.nn.functional.__dict__.pop("rms_norm", None)
            with torch.inference_mode():
                actual = norm(value)
        torch.testing.assert_close(actual, reference)
        self.assertTrue(torch.isfinite(actual).all())

    def test_roformer_low_precision_fallback_matches_native_rms_norm(self):
        import torch
        norm = norm_class("tools/pymss_core/modules/bs_roformer/transformer.py")(3).half().eval()
        with torch.no_grad():
            norm.gamma.copy_(torch.tensor([0.3, 1.7, 2.9], dtype=torch.float16))
        value = torch.tensor([[[1., 2., 3.], [0., 0., 0.]]], dtype=torch.float16)
        native = getattr(torch.nn.functional, "rms_norm", None)
        if native:
            # The compatibility implementation accumulates in FP32, including
            # epsilon, so use the native FP32 operation as its reference.
            expected = native(value.float(), (3,), norm.gamma.float(), eps=1e-12).half()
        else:
            expected = (value.float() / torch.sqrt(value.float().square().mean(-1, keepdim=True) + 1e-12) * norm.gamma.float()).half()
        with patch.dict(torch.nn.functional.__dict__):
            torch.nn.functional.__dict__.pop("rms_norm", None)
            with torch.inference_mode():
                actual = norm(value)
        torch.testing.assert_close(actual, expected, atol=1e-3, rtol=1e-3)
        self.assertTrue(torch.isfinite(actual).all())
