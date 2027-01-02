"""Exercise the desktop route from the library to a fullscreen song, without a speaker."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import QFile, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu, QMessageBox

from karaoke import gui, package, player
from karaoke.timeline import Project, Word


class LibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            cls.app = gui.QApplication.instance() or gui.QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(gui.i18n, "SETTINGS", self.root / "settings.json"))
        gui.i18n.save_settings(ui_language="en", library=str(self.root))
        self.w = gui.Window()
        self.addCleanup(self.w.close)
        self.w.show()
        self.lib = self.w.library

    def test_create_in_remembered_library_without_changing_mp4_destination(self):
        w = self.w
        mp4 = self.root / "videos"
        mp4.mkdir()
        w.set_destination(mp4)
        w.tabs.button(1).click()
        self.assertIn("KYO", self.lib.empty.text())
        folder = self.root / "songs"
        folder.mkdir()
        with patch.object(gui.QFileDialog, "getExistingDirectory", return_value=str(folder)):
            self.lib.change.click()
        source = self.root / "Song.mp3"
        source.touch()
        with patch.object(gui.QFileDialog, "getOpenFileNames", return_value=([str(source)], "")):
            self.lib.add.click()
        self.assertTrue(w.is_kyo and w.create_page.isVisible())
        self.assertEqual(w.audio.song, source)
        self.assertEqual(w.out_note.full, str(folder))
        self.assertEqual(w.go.text().strip(), "Add to library")
        restored = gui.Window()
        self.addCleanup(restored.close)
        self.assertTrue(restored.is_kyo)
        self.assertIsNone(restored.audio.song)
        self.assertEqual(restored.library.folder, folder)
        restored.format_select.setCurrentIndex(0)
        self.assertEqual(restored.out_note.full, str(mp4))

    def test_search_play_and_refresh(self):
        paths = [self.root / name for name in ("01.kyo", "02.KYO", "broken.kyo", "ignored.mp4")]
        for path in paths:
            path.touch()

        def metadata(path):
            if path == paths[2]:
                raise ValueError()
            return ("Улёт", "Duet", 90_000) if path == paths[0] else ("Light", "Artist", 61_000)

        with patch.object(package, "read_info", side_effect=metadata), patch.object(player, "play_song") as play:
            self.w.tabs.button(1).click()
            self.assertEqual(self.lib.list.count(), 2)
            self.assertEqual(self.lib.skipped, ["broken.kyo"])
            self.lib.search.setText("Уле\u0308т")
            self.assertEqual(self.lib.first, paths[0])
            self.lib.search.setText("УЛЕ  duet")
            self.app.processEvents()
            self.assertEqual(self.lib.first, paths[0])
            self.assertIn("1:30", self.lib.count.text())
            QTest.keyClick(self.lib.search, Qt.Key.Key_Return)
            play.assert_called_once_with(self.w, paths[0])
            play.reset_mock()
            self.w.ui_select.setCurrentText("RU")
            self.assertEqual(self.lib.search.text(), "УЛЕ  duet")
            self.assertIn("Песен", self.lib.count.text())
            view = self.lib.list
            row = view.visualItemRect(view.item(1))
            self.assertFalse(row.isEmpty())
            QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=view.itemDelegate().target(row).center())
            play.assert_called_once_with(self.w, paths[0])
            paths[0].unlink()
            self.lib.reload.click()
            self.assertIsNone(self.lib.first)
            self.assertTrue(self.lib.empty.isVisible())

    def test_download_targets_row_without_starting_playback(self):
        source = self.root / "Song.kyo"
        source.touch()
        with patch.object(package, "read_info", return_value=("Song", "Duet", 10_000)):
            self.w.tabs.button(1).click()
        self.app.processEvents()
        view = self.lib.list
        row = view.visualItemRect(view.item(0))
        target = view.itemDelegate().download_target(row).center()
        name = self.root / "минус"
        with (patch.object(gui, "choose_export", return_value="audio"),
              patch.object(gui.QFileDialog, "getSaveFileName", return_value=(str(name), "Opus (*.opus)")),
              patch.object(gui, "export_instrumental") as export,
              patch.object(player, "play_song") as play):
            QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=target)
            self.assertTrue(self.w.export_job.wait(5000))
            self.app.processEvents()
            self.assertIsNone(self.w.export_job)
            export.assert_called_once_with(source, name.with_suffix(".opus"), overwrite=False)
            self.assertIn("Backing track saved", self.w.export_note.full)
            play.assert_not_called()

    def test_row_cursors_and_confirmed_removal_only_for_the_selected_kyo(self):
        song = self.root / "Song.kyo"
        song.touch()
        self.enterContext(patch.object(package, "read_info", return_value=("Song", "Duet", 11_000)))
        self.w.show_result(song)
        self.w.tabs.button(1).click()
        self.app.processEvents()
        view = self.lib.list
        row = view.visualItemRect(view.item(0))
        delegate = view.itemDelegate()
        for target in (delegate.download_target, delegate.target, delegate.more_target):
            QTest.mouseMove(view.viewport(), target(row).center())
            self.assertEqual(view.viewport().cursor().shape(), Qt.CursorShape.PointingHandCursor)
        QTest.mouseMove(view.viewport(), row.center())
        self.assertNotEqual(view.viewport().cursor().shape(), Qt.CursorShape.PointingHandCursor)
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=delegate.more_target(row).center())
        menu = self.w.findChild(QMenu)
        self.assertEqual(menu.actions()[0].text(), "Remove from library")
        observed = []

        def respond(confirm):
            dialog = self.app.activeModalWidget()
            observed.append((dialog.defaultButton().text(), dialog.informativeText()))
            role = QMessageBox.ButtonRole.DestructiveRole if confirm else QMessageBox.ButtonRole.RejectRole
            next(btn for btn in dialog.buttons() if dialog.buttonRole(btn) == role).click()

        def fake_trash(filename):
            song.rename(self.root / "recycled")
            return True, ""

        with patch.object(QFile, "moveToTrash", side_effect=fake_trash) as trash:
            QTimer.singleShot(0, lambda: respond(False))
            menu.actions()[0].trigger()
            trash.assert_not_called()
            self.assertTrue(song.exists())
            self.assertEqual(view.count(), 1)
            QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=delegate.more_target(row).center())
            menu = self.w.findChild(QMenu)
            QTimer.singleShot(0, lambda: respond(True))
            menu.actions()[0].trigger()
            trash.assert_called_once_with(str(song))
            self.assertIsNone(self.w.result)
            self.assertEqual(view.count(), 0)
        self.assertEqual(observed[0][0], "Cancel")
        self.assertIn(song.name, observed[0][1])

    def test_controls_and_return_to_search(self):
        project = Project("Song", "Duet", 60_000, [Word("Test", 8000, 9000)])
        self.w.tabs.button(1).click()
        self.lib.search.setText("test")
        observed = []
        with (patch.object(player, "AudioPlayer") as backend,
              patch.object(player, "unpack", return_value=(project, self.root / "song.opus", []))):
            audio = backend.return_value
            audio.position_ms, audio.finished, audio.error = 7100, False, None
            audio.play.side_effect = lambda: setattr(audio, "paused", False)
            audio.pause.side_effect = lambda: setattr(audio, "paused", True)

            def check():
                p = self.app.activeModalWidget()
                if not p:
                    for dialog in self.w.findChildren(player.Player):
                        dialog.reject()
                    return
                try:
                    observed.append(p.isFullScreen())
                    QTest.keyClick(p, Qt.Key.Key_Space)
                    observed.append(audio.paused)
                    QTest.keyClick(p, Qt.Key.Key_Right)
                    p.key.plus.click()
                    p.speed.minus.click()
                    p.apply_effects()
                    p.reset()
                    observed.append(tuple(a.value for a in p.adjustments))
                finally:
                    QTest.keyClick(p, Qt.Key.Key_Escape)

            QTimer.singleShot(0, check)
            self.w.open_path(self.root / "song.kyo")
            self.assertEqual(observed, [True, True, (20, 0)])
            audio.seek.assert_called_once_with(12_100)
            audio.configure.assert_called_once_with(.95, 1)
            audio.reset.assert_called_once_with()
            audio.close.assert_called_once()
            self.assertTrue(self.lib.isVisible())
            self.assertEqual(self.lib.search.text(), "test")

    def test_unreadable_file(self):
        path = self.root / "broken.kyo"
        path.write_bytes(b"corrupt")
        with patch.object(gui.QMessageBox, "warning") as warn:
            self.w.open_path(path)
        self.assertIn("Could not open", warn.call_args.args[1])
