"""Use a disposable app folder so launcher checks never alter the user's installation."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
WINDOWS = sys.platform == "win32"


if WINDOWS or sys.platform == "darwin":
    class LauncherTests(unittest.TestCase):
        def setUp(self):
            self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "Тест Karaoke"
            self.root.mkdir()
            self.launcher = self.root / ("Karaoke.cmd" if WINDOWS else "Karaoke.command")
            shutil.copy2(ROOT / self.launcher.name, self.launcher)
            if WINDOWS:
                shutil.copy2(ROOT / "setup.ps1", self.root)

        def launch(self, *args, timeout=15):
            env = os.environ.copy()
            env.pop("KARAOKE_CPU", None)
            return subprocess.run([self.launcher, *args], env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=timeout)

        def test_invalid_options_stop_before_bootstrap(self):
            for flags in (("--unknown",), ("--cpu", "--rocm")):
                result = self.launch("--setup", *flags)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b"Usage:", result.stderr)
                self.assertFalse((self.root / ".tools").exists())

        if os.getenv("KARAOKE_TEST_BOOTSTRAP") == "1":
            def test_bootstrap_and_restart(self):
                # Exercise the real pinned uv and managed Python. Stop at the installer
                # boundary so there is no GUI, driver requirement or download of weights.
                package = self.root / "karaoke"
                package.mkdir()
                (package / "__init__.py").touch()
                (package / "install.py").write_text(
                    'import json, os, sys\n'
                    'from pathlib import Path\n'
                    'assert Path(sys.prefix).resolve() == Path(".venv").resolve()\n'
                    'assert sys.version_info[:3] == (3, 11, 18)\n'
                    'Path("options.json").write_text(json.dumps([sys.argv[1:], os.getenv("KARAOKE_CPU")]))\n',
                    encoding="utf-8",
                )
                options = self.root / "options.json"
                cases = [("--repair", "--cpu"), ()]
                if WINDOWS:
                    cases.append(("--rocm",))
                for flags in cases:
                    result = self.launch(*flags, "--setup", timeout=240)
                    self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
                    args, override = json.loads(options.read_text())
                    expected = ["--no-gui", *flags]
                    if not WINDOWS and "--cpu" in flags:
                        expected.remove("--cpu")
                    self.assertCountEqual(args, expected)
                    self.assertEqual(override, "1" if not WINDOWS and "--cpu" in flags else None)
                    options.unlink()
