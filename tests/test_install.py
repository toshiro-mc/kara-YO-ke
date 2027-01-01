"""Exercise setup without network traffic or a real user's model cache."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from karaoke import install, models


class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "Тест установки"
        (self.root / ".venv").mkdir(parents=True)
        (self.root / ".tools").mkdir()
        (self.root / "karaoke").mkdir()
        (self.root / "karaoke/models.py").touch()
        (self.root / "setup.ps1").touch()
        (self.root / "requirements.txt").write_text("# test\n", encoding="utf-8")
        self.enterContext(patch.multiple(install, ROOT=self.root, TOOLS=self.root / ".tools",
                                         PACKAGES=self.root / "requirements.txt",
                                         READY=self.root / ".venv/karaoke.ready"))
        self.enterContext(patch.object(sys, "prefix", str(self.root / ".venv")))
        self.enterContext(patch.object(sys, "argv", ["install", "--no-gui"]))
        self.enterContext(patch.object(models, "ROOT", self.root / ".models"))
        self.enterContext(patch.dict(models.WEIGHTS, {}, clear=True))
        models.ROOT.mkdir()
        for name, data in [("a", b"xx"), ("b", b"yyyyyy")]:
            (models.ROOT / name).write_bytes(data)
            models.WEIGHTS[name] = (name, len(data), sha256(data).hexdigest(), "https://example.invalid")
        self.enterContext(patch.object(install, "packages_ready", return_value=True))
        self.step = self.enterContext(patch.object(install, "run_step"))
        self.fetch = self.enterContext(patch("karaoke.models.urllib.request.urlopen",
                                              side_effect=AssertionError("unexpected network")))
        self.enterContext(patch("builtins.print"))

    def test_weighted_progress_and_offline_restart(self):
        events = []
        models.prepare_all(lambda percent, msg: events.append(percent))
        self.assertIn(25, events)
        self.assertEqual(events, sorted(events))
        self.assertEqual(events[-1], 100)
        install.install("cpu", False, lambda *_: None)
        self.assertEqual(json.loads(install.READY.read_text())["variant"], "cpu")
        self.step.reset_mock()
        with patch.object(install, "variant_for_machine", return_value="cu126"):
            install.main()
        self.step.assert_not_called()
        self.fetch.assert_not_called()

    def test_changed_files_trigger_verification(self):
        before = install.state("cpu")
        install.PACKAGES.write_text("# changed\n", encoding="utf-8")
        self.assertNotEqual(before, install.state("cpu"))
        (models.ROOT / "a").unlink()
        self.assertIsNone(install.state("cpu"))

    def test_never_claim_success_after_failure(self):
        for error in (KeyboardInterrupt, RuntimeError("runtime failure")):
            install.READY.write_text("1")
            self.step.side_effect = error
            with self.assertRaises((KeyboardInterrupt, RuntimeError)):
                install.install("cpu", False, lambda *_: None)
            self.assertFalse(install.READY.exists())

    def test_cpu_and_cuda_wheel_selection(self):
        for variant in ("cpu", "cu126"):
            with patch.object(install, "packages_ready", side_effect=[False, True]), \
                    patch.object(install, "installed", return_value=False), \
                    patch.object(models, "download") as download, \
                    patch.object(models, "prepare_all"):
                install.install(variant, False, lambda *_: None)
                self.assertEqual(len(download.call_args_list), 2)
                for call in download.call_args_list:
                    target, size, digest, url, *_ = call.args
                    self.assertIn(f"+{variant}-cp311-cp311-win_amd64.whl", target.name)
                    self.assertIn(f"/whl/{variant}/", url)
                    self.assertIn(f"%2B{variant}", url)
                    self.assertEqual(len(digest), 64)
                    self.assertGreater(size, 0)

    def test_dependency_only_upgrade_keeps_verified_torch_build(self):
        with patch.object(install, "packages_ready", side_effect=[False, True]), \
                patch.object(install, "installed", return_value=True), \
                patch.object(models, "download") as download, patch.object(models, "prepare_all"):
            install.install("cpu", False, lambda *_: None)
            download.assert_not_called()
            self.assertIn(install.PACKAGES, self.step.call_args_list[0].args[0])
