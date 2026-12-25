"""Headless tests of the desktop workflow. Never launches a real conversion."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import QMimeData, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QDropEvent

from karaoke import gui


class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            cls.app = gui.QApplication.instance() or gui.QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.song = Path(folder.name) / "Песня.mp3"
        self.song.touch()
        self.window = gui.Window()
        self.addCleanup(self.window.close)

    def test_find_text_and_reset_when_switching_songs(self):
        common = self.song.with_name("lyrics.txt")
        common.touch()
        self.window.select_song(self.song)
        self.assertEqual(self.window.lyrics, common)
        other = self.song.with_name("Другая.wav")
        other.touch()
        self.window.select_song(other)
        self.assertIsNone(self.window.lyrics)
        specific = self.song.with_suffix(".txt")
        specific.touch()
        self.window.select_song(self.song)
        self.assertEqual(self.window.lyrics, specific)

    def test_drop_files_and_edit_supplied_text_without_overwriting(self):
        text = self.song.with_name("Слова.txt")
        text.write_text("Раз", encoding="cp1251")
        images = [self.song.with_name(name) for name in ("фон2.png", "фон1.jpg")]
        files = QMimeData()
        files.setUrls([QUrl.fromLocalFile(str(path)) for path in [*images, self.song, text]])
        drop = QDropEvent(QPointF(), Qt.DropAction.CopyAction, files, Qt.MouseButton.LeftButton,
                          Qt.KeyboardModifier.NoModifier)
        self.window.dropEvent(drop)
        self.assertEqual(self.window.images, images)
        self.assertEqual(self.window.lyrics, text)

        def append_text():
            dialog = self.app.activeModalWidget()
            dialog.findChild(gui.QPlainTextEdit).appendPlainText("Два")
            dialog.accept()

        QTimer.singleShot(0, append_text)
        self.window.change_lyrics()
        self.assertEqual(self.window.lyrics, "Раз\nДва")
        self.assertEqual(text.read_text(encoding="cp1251"), "Раз")

    def run_worker(self, cancel):
        class FakeConverter(gui.QProcess):
            def start(self, program, args):
                self.args = args
                super().start(program, ["-c", """
import sys, json
sys.stderr.write('model loaded')
print(json.dumps(dict(progress=54, message='processing')), flush=True)
if sys.stdin.readline().strip() == 'cancel':
    sys.exit(1)
print(json.dumps(dict(result='video.mp4')), flush=True)
"""])

        self.window.select_song(self.song)
        self.window.lyrics = "Строка один\nСтрока два"
        self.window.refresh()
        with patch.object(gui, "QProcess", FakeConverter), patch.object(gui.QMessageBox, "warning") as warn:
            self.window.start()
            proc = self.window.worker
            try:
                self.assertTrue(proc.waitForReadyRead(5000))
                self.assertEqual(self.window.bar.value(), 54)
                self.assertFalse(self.window.audio.isEnabled())
                text = Path(proc.args[proc.args.index("--lyrics") + 1])
                self.assertEqual(text.read_text(encoding="utf-8"), self.window.lyrics)
                if cancel:
                    self.window.cancel()
                else:
                    proc.write(b"finish\n")
                self.assertTrue(proc.waitForFinished(5000))
                self.assertFalse(text.exists())
                self.assertIsNone(self.window.worker)
                self.assertTrue(self.window.audio.isEnabled())
                warn.assert_not_called()
            finally:
                if proc.state() != gui.QProcess.ProcessState.NotRunning:
                    proc.kill()
                    proc.waitForFinished(5000)

    def test_convert_with_pasted_text(self):
        self.run_worker(False)
        self.assertEqual(self.window.result, Path("video.mp4"))

    def test_cancel(self):
        self.run_worker(True)
        self.assertIsNone(self.window.result)


if __name__ == "__main__":
    unittest.main()
