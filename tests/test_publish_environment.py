"""Release token environment checks never contact publishing services."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('publish_asset_credentials', ROOT / 'scripts/publish_asset.py')
publish = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publish)


class PublishCredentialTests(unittest.TestCase):
    def test_missing_environment_token_stops_before_running_cli(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(publish.subprocess, 'run') as run:
            with self.assertRaisesRegex(SystemExit, 'CNB_TOKEN'):
                publish.cnb('releases', 'list-releases')
            run.assert_not_called()

    def test_provided_environment_preserves_cli_invocation(self):
        result = types.SimpleNamespace(returncode=0, stdout='status: 200\nid: fixture\n', stderr='')
        with patch.dict(os.environ, {'CNB_TOKEN': 'fixture-only'}, clear=True), \
             patch.object(publish.shutil, 'which', return_value='cnb-fixture'), \
             patch.object(publish.subprocess, 'run', return_value=result) as run:
            self.assertEqual(publish.cnb('releases', 'list-releases'), result.stdout)
            self.assertEqual(run.call_args.args[0], ['cnb-fixture', 'releases', 'list-releases'])
            self.assertNotIn('env', run.call_args.kwargs)

    def test_upload_wrapper_rejects_missing_environment_before_uploading(self):
        shell = shutil.which('pwsh') or shutil.which('powershell')
        if not shell:
            self.skipTest('PowerShell is not installed')
        env = {key: value for key, value in os.environ.items() if key.upper() != 'CNB_TOKEN'}
        result = subprocess.run([shell, '-NoProfile', '-NonInteractive', '-File',
                                 str(ROOT / 'scripts/upload_all.ps1')], env=env,
                                capture_output=True, text=True, errors='replace', timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Set CNB_TOKEN', result.stderr)


if __name__ == '__main__':
    unittest.main()
