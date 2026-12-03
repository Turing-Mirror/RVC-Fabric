"""Execute restricted loading with real PyTorch, never unrestricted pickle."""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from infer.lib.safe_load import safe_torch_load, UnsafeCheckpointError


class Payload:
    def __reduce__(self):
        return os.system, ('echo executed > security-pickle-executed.txt',)


@unittest.skipUnless(importlib.util.find_spec('torch'), 'requires CPU PyTorch for real serialization tests')
class CheckpointSecurityTests(unittest.TestCase):
    def test_crafted_pickle_is_rejected_without_execution(self):
        import torch
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory) / 'evil.pth'
            torch.save({'weight': Payload(), 'config': [48000]}, checkpoint)
            # Patch the pickle target as an additional execution detector.
            with patch('os.system', side_effect=AssertionError('pickle executed')):
                for mmap in (False, True):
                    with self.assertRaises(UnsafeCheckpointError) as caught:
                        safe_torch_load(checkpoint, mmap=mmap)
                    self.assertEqual(caught.exception.message_code, 'model.safeLoadRejected')
            self.assertFalse(Path('security-pickle-executed.txt').exists())

    def test_normal_tensor_metadata_checkpoint_loads(self):
        import torch
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory) / 'normal.pth'
            for legacy in (False, True):
                torch.save({'weight': {'voice': torch.arange(4)}, 'config': [1, 48000], 'version': 'v2'},
                           checkpoint, _use_new_zipfile_serialization=not legacy)
                loaded = safe_torch_load(checkpoint, mmap=True)
                self.assertTrue(torch.equal(loaded['weight']['voice'], torch.arange(4)))
                self.assertEqual(loaded['config'], [1, 48000])

    def test_no_unrestricted_override_or_old_api(self):
        import torch
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory) / 'normal.pth'
            torch.save({'weight': {}}, checkpoint)
            with self.assertRaises(UnsafeCheckpointError):
                safe_torch_load(checkpoint, weights_only=False)
            calls = []
            def old_load(*args, **kwargs):
                calls.append(kwargs)
                raise TypeError('weights_only unavailable')
            loader_attribute = '_rvc_restricted_original_load' if hasattr(torch, '_rvc_restricted_original_load') else 'load'
            with patch.object(torch, loader_attribute, old_load), self.assertRaises(UnsafeCheckpointError):
                safe_torch_load(checkpoint)
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0]['weights_only'])

    def test_torchscript_is_rejected_before_dispatch(self):
        import torch
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory) / 'script.pt'
            torch.jit.trace(torch.nn.Identity(), torch.zeros(1)).save(str(checkpoint))
            with patch.object(torch, 'load', side_effect=AssertionError('unexpected dispatch')):
                with self.assertRaises(UnsafeCheckpointError):
                    safe_torch_load(checkpoint)

    def test_worker_policy_also_restricts_third_party_torch_load(self):
        import torch
        from infer.lib.safe_load import install_checkpoint_policy
        original = torch.load
        missing = object()
        policy_original = getattr(torch, '_rvc_restricted_original_load', missing)
        try:
            install_checkpoint_policy()
            with tempfile.TemporaryDirectory() as directory:
                checkpoint = Path(directory) / 'evil.pth'
                torch.save(Payload(), checkpoint)
                with self.assertRaises(UnsafeCheckpointError):
                    torch.load(checkpoint, weights_only=False)
                with self.assertRaises(UnsafeCheckpointError):
                    torch.load(checkpoint)
            self.assertFalse(Path('security-pickle-executed.txt').exists())
        finally:
            torch.load = original
            if policy_original is missing:
                if hasattr(torch, '_rvc_restricted_original_load'):
                    del torch._rvc_restricted_original_load
            else:
                torch._rvc_restricted_original_load = policy_original

    def test_legacy_tar_is_refused_before_torch_reads_pickle(self):
        import torch
        import tarfile
        import io
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory) / 'legacy.pth'
            with tarfile.open(checkpoint, 'w') as archive:
                entry = tarfile.TarInfo('pickle')
                entry.size = 4
                archive.addfile(entry, io.BytesIO(b'evil'))
            with patch.object(torch, 'load', side_effect=AssertionError('unsafe TAR dispatch')):
                with self.assertRaises(UnsafeCheckpointError):
                    safe_torch_load(checkpoint)

    def test_separation_model_type_cannot_enable_pickle_loading(self):
        import torch
        # Load the actual checkpoint module without importing optional MSS audio libraries.
        spec = importlib.util.spec_from_file_location('mss_security_checkpoint',
            Path(__file__).resolve().parents[1] / 'tools/pymss_core/checkpoint.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory) / 'separation.pth'
            torch.save(Payload(), checkpoint)
            for kind in ('htdemucs', 'apollo', 'vr', None):
                with self.assertRaises(UnsafeCheckpointError):
                    module.load_checkpoint(checkpoint, model_type=kind)
            self.assertFalse(Path('security-pickle-executed.txt').exists())
            torch.save({'state_dict': {'weight': torch.arange(2)}}, checkpoint)
            for kind in ('htdemucs', 'apollo', None):
                state = module.load_state_dict(checkpoint, model_type=kind)
                self.assertTrue(torch.equal(state['weight'], torch.arange(2)))
