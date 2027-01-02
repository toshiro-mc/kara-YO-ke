"""Verify fullscreen behaviour without touching the actual Windows taskbar."""

import ctypes as c
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, call, patch

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QRawFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from karaoke import player
from karaoke.timeline import Project, Word


class FullscreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            cls.app = QApplication.instance() or QApplication([])

    def test_modal_player_covers_parent_screen_and_clears_its_mark_on_escape(self):
        parent = QWidget()
        parent.t = str
        parent.move(170, 90)
        parent.show()
        self.addCleanup(parent.close)
        project = Project("Song", "", 15_000, [Word("Test", 10_000, 11_000)], label_language="en")
        audio = Mock(position_ms=0, paused=False, error=None, finished=False)
        window = player.Player(parent, project, [], audio)
        opened = []

        def inspect():
            opened.append((int(window.winId()), self.app.activeModalWidget(), window.isFullScreen(),
                           window.geometry(), window.windowFlags()))
            QTest.keyClick(window, Qt.Key.Key_Escape)

        with (patch.object(player.QGuiApplication, "platformName", return_value="windows"),
              patch.object(window, "raise_") as raise_window,
              patch.object(player, "_mark_fullscreen") as mark):
            QTimer.singleShot(0, inspect)
            window.run()
        hwnd, modal, fullscreen, geometry, flags = opened[0]
        self.assertIs(modal, window)
        self.assertTrue(fullscreen)
        self.assertEqual(geometry, parent.screen().geometry())
        self.assertFalse(flags & Qt.WindowType.WindowStaysOnTopHint)
        raise_window.assert_called_once()
        self.assertEqual(mark.call_args_list, [call(hwnd, True), call(hwnd, False)])
        audio.close.assert_called_once()

    def test_vocals_switch_and_mouse_reappear_on_compact_controls(self):
        parent = QWidget()
        parent.t = str
        self.addCleanup(parent.close)
        project = Project("Song", "", 15_000, [Word("Test", 10_000, 11_000)], label_language="en")
        for original in (False, True):
            audio = player.AudioPlayer(Path("backing.opus"), 15_000, 0,
                                       original=Path("original.opus") if original else None)
            self.addCleanup(audio.close)
            audio.pause = Mock()
            audio.seek = Mock()
            window = player.Player(parent, project, [], audio)
            self.addCleanup(window.close)
            window.resize(640, 450)
            window.show()
            self.app.processEvents()
            self.assertEqual(window.vocals is not None, original)
            self.assertEqual(window.vocal_volume is not None, original)
            if not original:
                window.close()
                continue
            with patch.object(player.AudioPlayer, "paused", False), \
                    patch.object(player.QCursor, "pos", return_value=window.mapToGlobal(QPoint(2, 2))):
                window.hide_controls()
            self.assertTrue(window.controls.isHidden())
            self.assertEqual(window.stage.cursor().shape(), Qt.CursorShape.BlankCursor)
            QTest.mouseMove(window.stage, window.controls.geometry().center())
            self.assertTrue(window.controls.isVisible())
            self.assertNotEqual(window.stage.cursor().shape(), Qt.CursorShape.BlankCursor)
            for btn in window.controls.findChildren(QPushButton):
                self.assertEqual(btn.cursor().shape(), Qt.CursorShape.PointingHandCursor)
            toggle = window.vocals
            volume = window.vocal_volume

            def check(percent):
                self.assertEqual(audio.vocal_level, percent)
                self.assertEqual(volume.label.text(), f"{percent}%")
                self.assertEqual(volume.minus.isEnabled(), percent > 0)
                self.assertEqual(volume.plus.isEnabled(), percent < 100)
                self.assertEqual(toggle.isChecked(), percent > 0)
                self.assertEqual(toggle.text(), "Вкл" if percent else "Выкл")

            check(0)
            toggle.click()
            check(100)
            self.app.processEvents()
            for label in volume.findChildren(QLabel):
                if os.name == "nt":
                    font = QRawFont.fromFont(label.font())
                    self.assertTrue(font.isValid())
                    self.assertNotIn(0, font.glyphIndexesForString(label.text()))
                self.assertGreaterEqual(label.width(), label.fontMetrics().horizontalAdvance(label.text()))
            self.assertLess(volume.minus.geometry().right(), volume.label.geometry().left())
            self.assertLess(volume.label.geometry().right(), volume.plus.geometry().left())
            self.assertFalse(any(label.text() == "Тембр" for label in window.controls.findChildren(QLabel)))
            for value in range(90, -1, -10):
                volume.minus.click()
                check(value)
            for value in range(10, 101, 10):
                volume.plus.click()
                check(value)
            for _ in range(5):
                volume.minus.click()
            toggle.click()
            check(0)
            toggle.click()
            window.apply_effects()
            check(50)
            window.speed.plus.click()
            window.key.minus.click()
            self.assertTrue(window.apply_timer.isActive())
            window.reset()
            self.assertFalse(window.apply_timer.isActive())
            check(100)
            volume.minus.click()
            toggle.click()
            window.reset()
            check(0)
            toggle.click()
            check(100)
            audio.pause.assert_not_called()
            audio.seek.assert_not_called()

    def test_player_passes_original_only_when_packaged(self):
        project = Project("Song", "", 15_000, [Word("Test", 10_000, 11_000)], label_language="en")

        def unpack(path, directory, *, include_original):
            self.assertTrue(include_original)
            if path.stem == "new":
                (directory / "original.opus").touch()
            return project, directory / "instrumental.opus", []

        with patch.object(player, "unpack", side_effect=unpack), patch.object(player, "Player"), \
                patch.object(player, "AudioPlayer") as backend:
            backend.return_value.error = None
            for name in ("old", "new"):
                player.play_song(None, Path(name + ".kyo"))
                track = backend.call_args.args[0]
                expected = track.with_name("original.opus") if name == "new" else None
                self.assertEqual(backend.call_args.kwargs["original"], expected)
                self.assertFalse(track.parent.exists())

    if os.name == "nt":
        def test_shell_receives_full_width_handle_and_releases_interface(self):
            calls = []

            @c.WINFUNCTYPE(c.c_long, c.c_void_p)
            def initialize(this):
                calls.append("init")
                return 0

            @c.WINFUNCTYPE(c.c_long, c.c_void_p, c.c_void_p, c.c_int)
            def mark(this, hwnd, enabled):
                calls.append((hwnd, enabled))
                return 0

            @c.WINFUNCTYPE(c.c_ulong, c.c_void_p)
            def release(this):
                calls.append("release")
                return 0

            table = (c.c_void_p * 9)()
            for index, method in ((2, release), (3, initialize), (8, mark)):
                table[index] = c.cast(method, c.c_void_p)
            interface = c.pointer(table)

            def create(clsid, outer, context, iid, address):
                c.cast(address, c.POINTER(c.c_void_p))[0] = c.addressof(interface)
                return 0

            with patch.object(c, "WinDLL") as dll:
                dll.return_value.CoCreateInstance.side_effect = create
                self.assertTrue(player._mark_fullscreen(0x123456789, True))
                dll.return_value.CoCreateInstance.side_effect = None
                dll.return_value.CoCreateInstance.return_value = -1
                self.assertFalse(player._mark_fullscreen(1234, False))
            self.assertEqual(calls, ["init", (0x123456789, 1), "release"])
