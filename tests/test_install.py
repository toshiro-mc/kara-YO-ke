"""Exercise setup without network traffic or a real user's model cache."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from karaoke import install, models

_REAL_PACKAGES_READY = install.packages_ready


class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "Тест установки"
        (self.root / ".venv").mkdir(parents=True)
        (self.root / ".tools").mkdir()
        (self.root / "karaoke").mkdir()
        (self.root / "karaoke/models.py").touch()
        (self.root / "setup.ps1").touch()
        (self.root / "Karaoke.command").touch()
        (self.root / "requirements.txt").write_text("# test\n", encoding="utf-8")
        self.enterContext(patch.multiple(install, ROOT=self.root, TOOLS=self.root / ".tools",
                                         PACKAGES=self.root / "requirements.txt",
                                         READY=self.root / ".venv/karaoke.ready"))
        self.enterContext(patch.object(sys, "prefix", str(self.root / ".venv")))
        self.enterContext(patch.object(sys, "platform", "win32"))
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
        mac_before = install.state("macos-arm64")
        (self.root / "Karaoke.command").write_bytes(b"# changed")
        self.assertNotEqual(mac_before, install.state("macos-arm64"))
        self.assertEqual(before, install.state("cpu"))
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

    def test_mac_requires_arm64_and_ignores_saved_windows_build(self):
        install.install("cpu", False, lambda *_: None)
        self.step.reset_mock()
        with patch.object(sys, "platform", "darwin"), patch.object(install.platform, "machine") as arch:
            arch.return_value = "x86_64"
            with self.assertRaisesRegex(RuntimeError, "Apple Silicon"):
                install.main()
            arch.return_value = "arm64"
            with patch.dict("os.environ", KARAOKE_CPU="1"):
                install.main()
            self.assertEqual(json.loads(install.READY.read_text())["variant"], "macos-arm64")
            self.assertEqual(self.step.call_args_list[0].args[0][0].name, "uv")
            self.step.reset_mock()
            install.main()
            self.step.assert_not_called()
        with patch.object(install, "variant_for_machine", return_value="cu126"):
            install.main()
        self.assertEqual(json.loads(install.READY.read_text())["variant"], "cu126")
        self.fetch.assert_not_called()

    def test_native_wheel_selection(self):
        for variant in ("cpu", "cu126", "macos-arm64"):
            with self.subTest(variant=variant), patch.object(install, "packages_ready", side_effect=[False, True]), \
                    patch.object(install, "installed", return_value=False), \
                    patch.object(models, "download") as download, \
                    patch.object(models, "prepare_all"):
                self.step.reset_mock()
                install.install(variant, False, lambda *_: None)
                command = self.step.call_args_list[0].args[0]
                self.assertEqual(command[0].name, "uv" if variant == "macos-arm64" else "uv.exe")
                self.assertEqual(len(download.call_args_list), 2)
                for call in download.call_args_list:
                    target, size, digest, url, name, _ = call.args
                    self.assertIn(target, command)
                    if variant == "macos-arm64":
                        self.assertTrue(target.name.startswith(f"{name}-2.8.0-cp311-"))
                        self.assertTrue(target.name.endswith("-macosx_11_0_arm64.whl"))
                        self.assertTrue(url.startswith("https://files.pythonhosted.org/"))
                        self.assertTrue(url.endswith(target.name))
                    else:
                        self.assertIn(f"+{variant}-cp311-cp311-win_amd64.whl", target.name)
                        self.assertIn(f"/whl/{variant}/", url)
                        self.assertIn(f"%2B{variant}", url)
                    self.assertRegex(digest, r"^[0-9a-f]{64}$")
                    self.assertGreater(size, 0)

    def test_mac_torch_versions_have_no_windows_local_tag(self):
        with patch.object(install, "installed", side_effect=lambda name, version: version == "2.8.0"):
            self.assertTrue(_REAL_PACKAGES_READY("macos-arm64"))
            self.assertFalse(_REAL_PACKAGES_READY("cpu"))
            self.assertFalse(_REAL_PACKAGES_READY("cu126"))

    def test_dependency_only_upgrade_keeps_verified_torch_build(self):
        for variant in ("cpu", "cu126", "macos-arm64"):
            with self.subTest(variant=variant), patch.object(install, "packages_ready", side_effect=[False, True]), \
                    patch.object(install, "installed", return_value=True), \
                    patch.object(models, "download") as download, patch.object(models, "prepare_all"):
                self.step.reset_mock()
                install.install(variant, False, lambda *_: None)
                download.assert_not_called()
                self.assertIn(install.PACKAGES, self.step.call_args_list[0].args[0])

    def test_explicit_rocm_overrides_nvidia_and_cpu_restores_cpu_build(self):
        install.READY.write_text(json.dumps(install.state("cu126")), encoding="utf-8")
        with patch.object(install, "variant_for_machine", return_value="cu126"), \
                patch.object(install, "detect_amd_rocm_arch", return_value="gfx1102"):
            with patch.object(sys, "argv", [*sys.argv, "--rocm"]):
                install.main()
            self.assertEqual(json.loads(install.READY.read_text())["variant"], "rocm-gfx1102")
            self.step.reset_mock()
            install.main()
            self.step.assert_not_called()
            with patch.object(sys, "argv", [*sys.argv, "--cpu"]):
                install.main()
            self.assertEqual(json.loads(install.READY.read_text())["variant"], "cpu")

    def test_unsupported_rocm_keeps_existing_installation(self):
        previous = json.dumps(install.state("cpu"))
        install.READY.write_text(previous, encoding="utf-8")
        sys.argv.append("--rocm")
        with patch.object(install, "detect_amd_rocm_arch", return_value=None), \
                self.assertRaisesRegex(RuntimeError, "AMD Radeon"):
            install.main()
        self.step.assert_not_called()
        self.assertEqual(install.READY.read_text(encoding="utf-8"), previous)

    def test_rocm_rejects_non_windows_and_conflicting_choices(self):
        for platform, args in (("darwin", ["--rocm"]), ("win32", ["--rocm", "--cpu"])):
            with self.subTest(platform=platform), patch.object(sys, "platform", platform), \
                    patch.object(sys, "argv", [*sys.argv, *args]), patch("sys.stderr"), \
                    self.assertRaises(SystemExit) as exc:
                install.main()
            self.assertEqual(exc.exception.code, 2)
        self.step.assert_not_called()

    def test_repair_redetects_radeon_on_existing_cpu_install(self):
        install.READY.write_text(json.dumps(install.state("cpu")), encoding="utf-8")
        with patch.object(install, "variant_for_machine", return_value="rocm-gfx1201"), \
                patch.object(install, "install") as run:
            install.main()
            run.assert_not_called()
            sys.argv.append("--repair")
            install.main()
            run.assert_called_once_with("rocm-gfx1201", True, install.console_progress)

    def test_amd_rocm_variant_detection_and_priority(self):
        fake_root = self.root / "win"
        nvsmi = fake_root / "System32/nvidia-smi.exe"
        nvsmi.parent.mkdir(parents=True)
        with patch.dict("os.environ", {"SystemRoot": str(fake_root)}, clear=True), \
                patch.object(install, "detect_amd_rocm_arch", return_value="gfx1201"):
            self.assertEqual(install.variant_for_machine(), "rocm-gfx1201")
            nvsmi.write_bytes(b"")
            self.assertEqual(install.variant_for_machine(), "cu126")
        with patch.dict("os.environ", {"SystemRoot": str(self.root / "empty")}, clear=True), \
                patch.object(install, "detect_amd_rocm_arch", return_value=None):
            self.assertEqual(install.variant_for_machine(), "cpu")

    def test_rocm_install_uses_pip_for_rocm_wheels_and_preserves_offline_restart(self):
        with patch.object(install, "packages_ready", side_effect=[False, True]):
            install.install("rocm-gfx1201", False, lambda *_: None)
        commands = [call.args[0] for call in self.step.call_args_list]
        self.assertTrue(any("pip" in cmd and "-r" in cmd for cmd in commands))
        rocm_cmds = [cmd for cmd in commands if install.ROCM_INDEX in cmd]
        self.assertEqual(len(rocm_cmds), 1)
        self.assertIn(f"torch[device-gfx1201]=={install.ROCM_TORCH_VERSION}", rocm_cmds[0])
        self.assertIn(f"torchaudio=={install.ROCM_TORCHAUDIO_VERSION}", rocm_cmds[0])
        self.assertIn("-c", rocm_cmds[0])
        self.assertEqual(json.loads(install.READY.read_text())["variant"], "rocm-gfx1201")

        self.step.reset_mock()
        with patch.object(install, "variant_for_machine", return_value="cpu"):
            install.main()
        self.step.assert_not_called()

    def test_rocm_packages_ready_checks_rocm_distributions(self):
        versions = {
            "torch": install.ROCM_TORCH_VERSION,
            "torchaudio": install.ROCM_TORCHAUDIO_VERSION,
            "amd-torch-device-gfx1201": install.ROCM_TORCH_VERSION,
            "rocm": install.ROCM_VERSION,
            "rocm-sdk-core": install.ROCM_VERSION,
            "rocm-sdk-libraries": install.ROCM_VERSION,
            "rocm-sdk-device-gfx1201": install.ROCM_VERSION,
        }
        with patch.object(install, "installed", side_effect=lambda name, ver: versions.get(name) == ver):
            self.assertTrue(_REAL_PACKAGES_READY("rocm-gfx1201"))
            self.assertFalse(_REAL_PACKAGES_READY("rocm-gfx1100"))
        versions.pop("rocm-sdk-core")
        with patch.object(install, "installed", side_effect=lambda name, ver: versions.get(name) == ver):
            self.assertFalse(_REAL_PACKAGES_READY("rocm-gfx1201"))
