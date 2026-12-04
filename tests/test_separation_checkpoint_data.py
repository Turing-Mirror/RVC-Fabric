"""Separation metadata is data; it cannot import or execute stored classes."""
import importlib.util
import io
import os
from pathlib import Path
import pickle
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from infer.lib.safe_load import safe_torch_load, UnsafeCheckpointError
from infer.lib.checkpoint_data import _NumericDType, _numeric_scalar, _latin1_bytes, separation_pickle


class Payload:
    def __reduce__(self):
        return eval, ("__import__('os').environ.__setitem__('RVC_SEPARATION_PICKLE_EXECUTED', '1')",)


@unittest.skipUnless(importlib.util.find_spec("torch"), "requires real PyTorch")
class SeparationCheckpointDataTests(unittest.TestCase):
    def setUp(self):
        import torch
        self.torch = torch
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "model.ckpt"

    def load(self):
        return safe_torch_load(self.path, checkpoint_kind="separation")

    def test_torch_version_becomes_plain_string_on_old_runtime(self):
        from torch.torch_version import TorchVersion
        self.torch.save({"version": TorchVersion("2.0.0"), "state_dict": {"w": self.torch.ones(2)}}, self.path)
        with patch.object(self.torch.serialization, "add_safe_globals", None, create=True):
            state = self.load()
        self.assertIs(type(state["version"]), str)
        self.assertEqual(state["version"], "2.0.0")
        self.assertTrue(self.torch.equal(state["state_dict"]["w"], self.torch.ones(2)))

    def test_rational_segment_metadata_keeps_its_exact_value(self):
        from fractions import Fraction
        from infer.lib.checkpoint_data import _fraction_data
        self.torch.save({"segment": Fraction(39, 5), "state": {}}, self.path)
        self.assertEqual(self.load()["segment"], Fraction(39, 5))
        self.assertEqual(_fraction_data("39/5"), Fraction(39, 5))
        self.assertEqual(_fraction_data(39, 5), Fraction(39, 5))

    def test_demucs_class_is_only_a_name_marker(self):
        module = types.ModuleType("demucs.demucs")
        original = type("Demucs", (), {"__module__": module.__name__})
        module.Demucs = original
        package = types.ModuleType("demucs")
        package.demucs = module
        with patch.dict(sys.modules, {"demucs": package, "demucs.demucs": module}):
            self.torch.save({"klass": original, "args": [], "kwargs": {}, "state": {}}, self.path)
        state = self.load()
        marker = state["klass"]
        self.assertIsNot(marker, original)
        self.assertEqual((marker.__module__, marker.__name__), ("demucs.demucs", "Demucs"))
        self.assertEqual(set(marker.__dict__) - {"__module__", "__dict__", "__weakref__", "__doc__"}, set())

    def test_omegaconf_metadata_never_runs_the_original_setstate(self):
        module = types.ModuleType("omegaconf.dictconfig")

        def unsafe_state(self, state):
            raise AssertionError("original metadata behaviour executed")

        original = type("DictConfig", (), {"__module__": module.__name__, "__setstate__": unsafe_state})
        module.DictConfig = original
        package = types.ModuleType("omegaconf")
        package.dictconfig = module
        metadata = original()
        metadata._content = {"learning_rate": 0.001}
        with patch.dict(sys.modules, {"omegaconf": package, "omegaconf.dictconfig": module}):
            self.torch.save({"hyper_parameters": metadata, "state_dict": {"w": self.torch.ones(2)}}, self.path)
        state = self.load()
        decoded = state["hyper_parameters"]
        self.assertIsNot(type(decoded), original)
        self.assertEqual(decoded._content, {"learning_rate": 0.001})
        self.assertTrue(self.torch.equal(state["state_dict"]["w"], self.torch.ones(2)))

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "requires the Runtime numpy dependency")
    def test_numpy_training_metrics_become_python_numbers(self):
        import numpy as np
        # The catalog's Demucs packages contain numeric training metrics.
        self.torch.save({"metric": np.float64(1.25), "state": {"w": self.torch.ones(1)}}, self.path)
        state = self.load()
        self.assertIs(type(state["metric"]), float)
        self.assertEqual(state["metric"], 1.25)

    def test_unknown_globals_remain_rejected_without_execution(self):
        self.torch.save(Payload(), self.path)
        with patch.dict(os.environ):
            os.environ.pop("RVC_SEPARATION_PICKLE_EXECUTED", None)
            with self.assertRaises(UnsafeCheckpointError):
                self.load()
            self.assertNotIn("RVC_SEPARATION_PICKLE_EXECUTED", os.environ)

    def test_stored_model_name_cannot_be_a_callable_gadget(self):
        unpickler = separation_pickle().Unpickler(io.BytesIO(b"cos\nsystem\n."))
        with self.assertRaises(pickle.UnpicklingError):
            unpickler.load()

    def test_pytorch_storage_wrapper_cannot_bypass_exact_module_names(self):
        self.torch.save({"w": self.torch.ones(2)}, self.path)
        with zipfile.ZipFile(self.path) as archive:
            contents = [(name, archive.read(name)) for name in archive.namelist()]
        with zipfile.ZipFile(self.path, "w") as archive:
            for name, data in contents:
                if name.endswith("data.pkl"):
                    self.assertIn(b"ctorch\nFloatStorage\n", data)
                    data = data.replace(b"ctorch\nFloatStorage\n", b"cuntrusted.module\nFloatStorage\n")
                archive.writestr(name, data)
        with self.assertRaises(UnsafeCheckpointError) as caught:
            self.load()
        self.assertIn("untrusted.module.FloatStorage", str(caught.exception))

    def test_caller_still_cannot_request_unrestricted_loading(self):
        self.torch.save({"w": self.torch.ones(1)}, self.path)
        with self.assertRaises(UnsafeCheckpointError):
            safe_torch_load(self.path, weights_only=False, checkpoint_kind="separation")

    def test_legacy_tar_remains_rejected(self):
        import tarfile
        with tarfile.open(self.path, "w") as archive:
            member = tarfile.TarInfo("pickle")
            member.size = 4
            archive.addfile(member, io.BytesIO(b"evil"))
        with self.assertRaises(UnsafeCheckpointError):
            self.load()

    def test_byte_adapter_does_not_dispatch_arbitrary_codecs(self):
        self.assertEqual(_latin1_bytes("\xff", "latin1"), b"\xff")
        with self.assertRaises(pickle.UnpicklingError):
            _latin1_bytes("data", "arbitrary-codec")

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "requires the Runtime numpy dependency")
    def test_numeric_adapter_refuses_object_or_structured_dtypes(self):
        for code in ("O", "V8"):
            with self.assertRaises(pickle.UnpicklingError):
                _numeric_scalar(_NumericDType(code), b"\0" * 8)
        with self.assertRaises(pickle.UnpicklingError):
            _numeric_scalar(_NumericDType("f8"), b"short")


if __name__ == "__main__":
    unittest.main()
