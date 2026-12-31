"""Exercise batch conversion and folder settings with the real Qt process protocol."""

import json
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
        if args[2] == "batch":
            self.manifest = json.loads(Path(args[3]).read_text(encoding="utf-8"))
            super().start(program, ["-c", """
import json, sys
from pathlib import Path
manifest = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
for item in manifest['items']:
    idx = item['index']
    print(json.dumps(dict(index=idx, progress=60, message='Проверяю файлы')), flush=True)
    command = sys.stdin.readline().strip()
    if command == 'cancel':
        sys.exit(130)
    if command == 'fail':
        print(json.dumps(dict(index=idx, error='bad track')), flush=True)
        continue
    out = str(Path(item['source']).with_suffix('.' + item['format']))
    print(json.dumps(dict(index=idx, result=out)), flush=True)
print(json.dumps(dict(batch_done=True)), flush=True)
""", args[3]])
            return
        self.manifest = None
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
        batch = self.ready()
        self.assertEqual(batch.args[2], "batch")
        items = batch.manifest["items"]
        self.assertEqual(len(items), 3)
        self.assertTrue(all(item["include_vocals"] for item in items))
        self.assertEqual(items[0]["lyrics"], str(self.songs[0].with_suffix(".txt")))
        temporary = Path(items[1]["lyrics"])
        self.assertEqual(temporary.read_text(), "second song")
        self.assertIsNone(items[2]["lyrics"])
        self.assertEqual(w.queue.overall.value(), 20)

        batch.write(b"ok\n")
        self.assertTrue(batch.waitForReadyRead(5000))
        self.assertEqual(w.queue.overall.value(), 53)

        batch.write(b"fail\n")
        self.assertTrue(batch.waitForReadyRead(5000))
        self.assertEqual(w.queue.overall.value(), 86)
        w.ui_select.setCurrentText("RU")
        self.assertIn("3/3", w.note.full)

        batch.write(b"ok\n")
        self.assertTrue(batch.waitForFinished(5000))
        self.assertIsNone(w.worker)
        self.assertFalse(temporary.exists())
        self.assertEqual(w.queue.current.error, "bad track")
        self.assertIn("Ошибок 1", w.queue.title.text())

        # Retrying a single failed song runs convert for only that song.
        w.go.click()
        retry = self.ready()
        self.assertEqual(retry.args[2], "convert")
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
        self.assertEqual(current.args[2], "batch")
        self.assertFalse(any(item["include_vocals"] for item in current.manifest["items"]))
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
        self.assertEqual(job.args[2], "batch")
        self.assertEqual(job.manifest["items"][0]["images"], [str(folder)])
        self.assertFalse(job.manifest["items"][0]["include_vocals"])
        self.w.cancel()
        self.assertTrue(job.waitForFinished(5000))

    def test_queue_tracks_concurrent_gpu_and_export_progress(self):
        w = self.w
        self.drop(self.songs)
        w.queue.active = 0
        w.queue.active_tracks = {0: (80, "Создаю видео"), 1: (40, "Отделяю вокал от музыки")}
        self.assertEqual(w.queue.overall_percent(), 40)
        w.queue.update_item(0, w.queue.tracks[0])
        w.queue.update_item(1, w.queue.tracks[1])
        self.assertIn("80%", w.queue.items.item(0).text())
        self.assertIn("40%", w.queue.items.item(1).text())

    def test_queue_auto_pairs_and_drops_lrc_lyrics(self):
        lrc = self.songs[1].with_suffix(".lrc")
        lrc.write_text("[00:05.00] Line one\n", encoding="utf-8")
        self.drop(self.songs)
        self.assertEqual([s.lyrics for s in self.w.queue.tracks],
                         [self.songs[0].with_suffix(".txt"), lrc, None])
        self.w.queue.clear.click()
        self.drop([self.songs[2], lrc])
        self.assertEqual(self.w.lyrics, lrc)
