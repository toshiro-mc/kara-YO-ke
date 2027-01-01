import argparse
import subprocess
import unittest
from unittest.mock import Mock, patch

from tv import update


class TvUpdateTests(unittest.TestCase):
    def test_refuses_ambiguous_offline_and_uninstalled_targets(self):
        for devices in ("", "tv offline", "tv unauthorized", "tv device\nphone device"):
            adb = Mock(return_value=devices)
            with self.assertRaises(RuntimeError):
                update.select_device(adb)
            adb.assert_called_once_with("devices")
        with self.assertRaises(RuntimeError):
            update.select_device(Mock(side_effect=["tv device", ""]))

    def test_target_must_be_the_requested_device(self):
        adb = Mock(side_effect=["tv device\nphone device", "package:/data/app/base.apk"])
        self.assertEqual(update.select_device(adb, "tv"), "tv")
        adb.assert_called_with("-s", "tv", "shell", "pm", "path", "app.karayoke.tv")
        with self.assertRaises(RuntimeError):
            update.select_device(Mock(return_value="phone device"), "tv")

    def test_network_endpoint(self):
        self.assertEqual(update.endpoint("192.168.10.5:41502"), "192.168.10.5:41502")
        for value in ("192.168.10.5", "8.8.8.8:5555", "10.0.0.2:65536", "127.0.0.1:0", "--help"):
            with self.assertRaises(argparse.ArgumentTypeError):
                update.endpoint(value)

    @patch("builtins.print")
    def test_update_uses_replace_and_never_uninstalls(self, _):
        def completed(out):
            return subprocess.CompletedProcess([], 0, stdout=out)
        responses = [completed("tv device"), completed("package:/data/app/base.apk"), completed("Success")]
        with patch.object(update, "find_adb", return_value="adb"), patch.object(update, "APK") as apk, \
                patch.object(update.sys, "argv", ["update.py"]), \
                patch.object(update.subprocess, "run", side_effect=responses) as run:
            apk.is_file.return_value = True
            self.assertEqual(update.main(), 0)
            last = run.call_args.args[0]
            self.assertEqual(last[:4], ["adb", "-s", "tv", "install"])
            self.assertIn("-r", last)
            self.assertNotIn("-d", last)
            self.assertEqual(run.call_count, 3)
