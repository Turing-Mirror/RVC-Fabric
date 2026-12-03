"""Hash-bound compatibility never reopens the checked path or opens pickle up."""
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from infer.lib import safe_load


class Payload:
    def __reduce__(self):
        return eval, ("__import__('os').environ.__setitem__('RVC_PINNED_PICKLE_EXECUTED', '1')",)


@unittest.skipUnless(importlib.util.find_spec("torch"), "requires real CPU PyTorch")
class BundledCheckpointTests(unittest.TestCase):
    # These are the GLOBAL opcodes in the small tensor fixture written below.
    globals_ = (("collections", "OrderedDict"), ("torch", "FloatStorage"),
                ("torch._utils", "_rebuild_tensor_v2"))

    def setUp(self):
        import torch
        self.torch = torch
        self.loader = getattr(torch, "_rvc_restricted_original_load", torch.load)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "hubert_base.pt"
        torch.save({"model": {"weight": torch.arange(4, dtype=torch.float32)}}, self.path)
        self.contents = self.path.read_bytes()
        self.profile = {"sha256": hashlib.sha256(self.contents).hexdigest(), "globals": self.globals_}
        self.table = patch.dict(safe_load._BUNDLED_CHECKPOINTS, {"fixture": self.profile})
        self.table.start()
        self.addCleanup(self.table.stop)

    def load(self, **kwargs):
        return safe_load.safe_torch_load(self.path, bundled_role="fixture", **kwargs)

    def test_pinned_bytes_load_without_add_safe_globals(self):
        loader = Mock(wraps=self.loader)
        with patch.object(self.torch.serialization, "add_safe_globals", None, create=True), \
             patch.object(self.torch, "_rvc_restricted_original_load", loader, create=True):
            state = self.load(safe_globals=(object,))
        self.assertTrue(self.torch.equal(state["model"]["weight"], self.torch.arange(4, dtype=self.torch.float32)))
        args, kwargs = loader.call_args
        self.assertIsInstance(args[0], io.BytesIO)
        self.assertIs(kwargs["weights_only"], False)
        self.assertEqual(kwargs["pickle_module"].__name__, "rvc_bundled_pickle")

    def test_load_uses_checked_bytes_if_path_changes_and_reads_file_only_once(self):
        def replace_then_load(source, **kwargs):
            self.path.write_bytes(b"replaced after hashing")
            self.assertEqual(source.getvalue(), self.contents)
            return self.loader(source, **kwargs)

        with patch.object(self.torch, "_rvc_restricted_original_load", replace_then_load, create=True), \
             patch("builtins.open", wraps=open) as opened:
            state = self.load()
        self.assertIn("weight", state["model"])
        self.assertEqual(sum(call.args[0] == str(self.path) for call in opened.call_args_list), 1)
        self.assertEqual(self.path.read_bytes(), b"replaced after hashing")

    def test_hash_mismatch_keeps_weights_only_loading(self):
        self.profile["sha256"] = "0" * 64
        loader = Mock(wraps=self.loader)
        with patch.object(self.torch, "_rvc_restricted_original_load", loader, create=True), \
             patch.object(safe_load, "_bundled_pickle", side_effect=AssertionError("untrusted compatibility path")):
            self.assertIn("model", self.load())
        self.assertTrue(loader.call_args.kwargs["weights_only"])
        self.assertNotIn("pickle_module", loader.call_args.kwargs)

    def test_hash_mismatch_keeps_old_runtime_metadata_rejection(self):
        self.profile["sha256"] = "0" * 64
        with patch.object(self.torch.serialization, "add_safe_globals", None, create=True):
            with self.assertRaises(safe_load.UnsafeCheckpointError):
                self.load(safe_globals=(object,))

    def test_known_filename_does_not_trust_modified_pickle(self):
        self.torch.save(Payload(), self.path)
        with patch.dict(os.environ), patch.object(safe_load, "_bundled_pickle",
                                                  side_effect=AssertionError("untrusted compatibility path")):
            os.environ.pop("RVC_PINNED_PICKLE_EXECUTED", None)
            with self.assertRaises(safe_load.UnsafeCheckpointError):
                self.load()
            self.assertNotIn("RVC_PINNED_PICKLE_EXECUTED", os.environ)

    def test_restricted_unpickler_also_rejects_extra_globals_after_a_hash_match(self):
        self.torch.save(Payload(), self.path)
        self.profile["sha256"] = hashlib.sha256(self.path.read_bytes()).hexdigest()
        with patch.dict(os.environ):
            os.environ.pop("RVC_PINNED_PICKLE_EXECUTED", None)
            with self.assertRaises(safe_load.UnsafeCheckpointError) as caught:
                self.load()
            self.assertIn("unsupported bundled checkpoint global", str(caught.exception))
            self.assertNotIn("RVC_PINNED_PICKLE_EXECUTED", os.environ)

    def test_caller_cannot_request_unrestricted_loading_even_with_matching_bytes(self):
        loader = Mock(side_effect=AssertionError("unexpected load"))
        with patch.object(self.torch, "_rvc_restricted_original_load", loader, create=True):
            with self.assertRaises(safe_load.UnsafeCheckpointError):
                self.load(weights_only=False)
        loader.assert_not_called()


if __name__ == "__main__":
    unittest.main()
