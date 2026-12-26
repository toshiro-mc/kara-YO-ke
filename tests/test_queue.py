"""Exercise batch conversion and folder settings with the real Qt process protocol."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QDropEvent

from karaoke import gui
from karaoke.backgrounds import slideshow


class Worker(gui.QProcess):
    def start(self, program, args):
        self.args = args
        super().start(program, ["-c", """
import json, sys
print(json.dumps(dict(progress=60, message='Проверяю файлы')), flush=True)
command = sys.stdin.readline().strip()
if command == 'fail':
    print(json.dumps(dict(error='bad track')), flush=True)
    sys.exit(1)
if command == 'cancel':
    sys.exit(130)
print(json.dumps(dict(result=sys.argv[1])), flush=True)
""", str(Path(args[3]).with_suffix("." + args[args.index("--format") + 1]))])


class QueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            cls.app = gui.QApplication.instance() or gui.QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(gui.i18n, "SETTINGS", self.root / "settings.json"))
        self.enterContext(patch.object(gui, "QProcess", Worker))
        gui.i18n.save_settings(ui_language="en", library=str(self.root), format="kyo")
        self.w = gui.Window()
        self.w.show()
        self.addCleanup(self.shutdown)
        self.songs = [self.root / (name + ".mp3") for name in ("One", "Two", "Три")]
        for song in self.songs:
            song.touch()
        self.songs[0].with_suffix(".txt").touch()
        (self.root / "lyrics.txt").touch()

    def shutdown(self):
        if self.w.worker:
            self.w.cancel()
            self.w.worker.waitForFinished(5000)
        self.w.close()

    def drop(self, paths):
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
        event = QDropEvent(QPointF(), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                           Qt.KeyboardModifier.NoModifier)
        self.w.dropEvent(event)
        self.assertTrue(event.isAccepted())

    def ready(self):
        worker = self.w.worker
        self.assertTrue(worker.waitForReadyRead(5000))
        self.assertEqual(self.w.bar.value(), 60)
        return worker

    def test_batch_uses_individual_lyrics_continues_on_failure_and_retries_only_failed(self):
        w = self.w
        self.drop(self.songs)
        for index in range(len(self.songs)):
            self.assertIn("Queued", w.queue.items.item(index).text())
        w.ui_select.setCurrentText("RU")
        self.assertIn("В очереди", w.queue.items.item(1).text())
        w.ui_select.setCurrentText("EN")
        self.assertEqual([s.lyrics for s in w.queue.tracks],
                         [self.songs[0].with_suffix(".txt"), None, None])
        w.queue.items.setCurrentRow(1)
        w.set_lyrics("second song")
        w.go.click()
        first = self.ready()
        self.assertEqual(w.queue.overall.value(), 20)
        self.assertIn("--include-vocals", first.args)
        self.assertEqual(first.args[first.args.index("--lyrics") + 1], str(self.songs[0].with_suffix(".txt")))
        first.write(b"ok\n")
        self.assertTrue(first.waitForFinished(5000))
        second = self.ready()
        self.assertEqual(w.queue.overall.value(), 53)
        temporary = Path(second.args[second.args.index("--lyrics") + 1])
        self.assertEqual(temporary.read_text(), "second song")
        second.write(b"fail\n")
        self.assertTrue(second.waitForFinished(5000))
        third = self.ready()
        self.assertFalse(temporary.exists())
        self.assertNotIn("--lyrics", third.args)
        self.assertEqual(w.queue.overall.value(), 86)
        w.ui_select.setCurrentText("RU")
        self.assertIn("3/3", w.note.full)
        third.write(b"ok\n")
        self.assertTrue(third.waitForFinished(5000))
        self.assertIsNone(w.worker)
        self.assertEqual(w.queue.current.error, "bad track")
        self.assertIn("Ошибок 1", w.queue.title.text())
        w.go.click()
        retry = self.ready()
        self.assertEqual(retry.args[3], str(self.songs[1]))
        self.assertEqual(w.queue.overall.value(), 86)
        retry.write(b"ok\n")
        self.assertTrue(retry.waitForFinished(5000))
        self.assertIsNone(w.worker)
        self.assertEqual([s.result for s in w.queue.tracks], [s.with_suffix(".kyo") for s in self.songs])
        w.queue.items.setCurrentRow(2)
        self.assertEqual(w.result, self.songs[2].with_suffix(".kyo"))

    def test_add_remove_cancel_and_resume(self):
        w = self.w
        with patch.object(gui.QFileDialog, "getOpenFileNames", return_value=(list(map(str, self.songs[:2])), "")):
            w.audio.click()
        self.drop(self.songs[1:])
        self.assertEqual(len(w.queue.tracks), 3)
        w.queue.remove.click()
        self.assertEqual(len(w.queue.tracks), 2)
        w.format_select.setCurrentIndex(0)
        w.go.click()
        current = self.ready()
        self.assertNotIn("--include-vocals", current.args)
        w.stop.click()
        self.assertTrue(current.waitForFinished(5000))
        self.assertIsNone(w.worker)
        self.assertEqual(w.note.full, "Cancelled")
        self.assertTrue(w.go.isEnabled())
        self.assertFalse(any(track.result for track in w.queue.tracks))
        w.queue.clear.click()
        self.assertFalse(w.go.isEnabled())
        self.assertTrue(w.audio.isVisible())

    def test_folder_is_remembered_rescanned_and_sampled_in_natural_order(self):
        folder = self.root / "Фото"
        folder.mkdir()
        for i in [20, 1, 5, 2]:
            gui.default_background(96, 54).save(folder / f"{i}.jpg")
        (folder / "skip.txt").touch()
        self.drop([*self.songs, folder])
        self.assertEqual([p.stem for p in self.w.images], ["1", "2", "5", "20"])
        self.assertEqual([p.stem for p in slideshow(folder, 12_000, 128)], ["1", "20"])
        self.w.vocals.setChecked(False)
        gui.default_background(96, 54).save(folder / "10.png")
        restored = gui.Window()
        self.addCleanup(restored.close)
        self.assertEqual(restored.image_folder, folder)
        self.assertEqual(len(restored.images), 5)
        self.assertFalse(restored.vocals.isChecked())
        self.assertFalse(restored.queue.tracks)
        self.w.go.click()
        job = self.ready()
        self.assertEqual(job.args[job.args.index("--image") + 1], str(folder))
        self.assertNotIn("--include-vocals", job.args)
        self.w.cancel()
        self.assertTrue(job.waitForFinished(5000))
