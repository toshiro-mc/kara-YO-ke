"""Exercise batch conversion and folder settings with the real Qt process protocol."""

import json
import os
from pathlib import Path
import tempfile
import time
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
failed = False
for item in manifest['items']:
    idx = item['index']
    print(json.dumps(dict(index=idx, progress=60, message='Проверяю файлы')), flush=True)
    command = sys.stdin.readline().strip()
    if command == 'cancel':
        sys.exit(130)
    if command == 'fatal':
        print(json.dumps(dict(error='batch failed')), flush=True)
        sys.exit(1)
    if command == 'fail':
        failed = True
        print(json.dumps(dict(index=idx, error='bad track')), flush=True)
        continue
    out = str(Path(item['source']).with_suffix('.' + item['format']))
    print(json.dumps(dict(index=idx, result=out)), flush=True)
print(json.dumps(dict(batch_done=True)), flush=True)
sys.exit(int(failed))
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

    def drop(self, paths, *, accepted=True):
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
        event = QDropEvent(QPointF(), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton,
                           Qt.KeyboardModifier.NoModifier)
        self.w.dropEvent(event)
        self.assertEqual(event.isAccepted(), accepted)

    def ready(self, row=None):
        worker = self.w.worker
        # A previous track's terminal event and the next progress notification
        # can arrive in separate reads, including partial lines.
        deadline = time.monotonic() + 5
        while self.w.bar.value() != 60 or (row is not None and self.w.queue.active != row):
            remaining = deadline - time.monotonic()
            self.assertGreater(remaining, 0)
            worker.waitForReadyRead(max(1, int(remaining * 1000)))
        return worker

    def test_batch_uses_individual_lyrics_continues_on_failure_and_retries_only_failed(self):
        w = self.w
        refresh = self.enterContext(patch.object(w.tv, "refresh"))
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
        self.ready(1)
        self.assertEqual(refresh.call_count, 1)
        self.assertEqual(w.queue.overall.value(), 53)

        batch.write(b"fail\n")
        self.ready(2)
        self.assertEqual(refresh.call_count, 1)
        self.assertEqual(w.queue.overall.value(), 86)
        w.ui_select.setCurrentText("RU")
        self.assertIn("3/3", w.note.full)

        batch.write(b"ok\n")
        self.assertTrue(batch.waitForFinished(5000))
        self.assertIsNone(w.worker)
        self.assertFalse(temporary.exists())
        self.assertEqual(batch.exitCode(), 1)
        self.assertEqual(refresh.call_count, 2)
        self.assertEqual(w.queue.current.error, "bad track")
        self.assertEqual(w.note.full, "bad track")
        self.assertIn("Ошибок 1", w.queue.title.text())

        # Retrying a single failed song runs convert for only that song.
        w.go.click()
        retry = self.ready()
        self.assertEqual(retry.args[2], "convert")
        self.assertEqual(retry.args[3], str(self.songs[1]))
        self.assertEqual(w.queue.overall.value(), 86)
        retry.write(b"ok\n")
        self.assertTrue(retry.waitForFinished(5000))
        self.assertEqual(refresh.call_count, 3)
        self.assertIsNone(w.worker)
        self.assertEqual([s.result for s in w.queue.tracks], [s.with_suffix(".kyo") for s in self.songs])
        w.queue.items.setCurrentRow(2)
        self.assertEqual(w.result, self.songs[2].with_suffix(".kyo"))

    def test_declining_tv_disconnect_restores_controls_after_batch_cancel(self):
        w = self.w
        self.drop(self.songs)
        w.go.click()
        batch = self.ready(0)
        answer = gui.QMessageBox.StandardButton
        with patch.object(w.tv, "server") as server, \
                patch.object(gui.QMessageBox, "question", side_effect=[answer.Yes, answer.No]) as prompt:
            server.has_clients.return_value = True
            self.assertFalse(w.close())
            self.assertTrue(batch.waitForFinished(5000))
            self.assertEqual(prompt.call_count, 2)
            server.stop.assert_not_called()
        self.assertFalse(w.closing)
        self.assertFalse(w.batch_mode)
        self.assertIsNone(w.queue.active)
        self.assertTrue(w.go.isVisible() and w.go.isEnabled())
        self.assertTrue(w.audio.isEnabled())
        self.assertTrue(w.stop.isHidden())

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

    def test_failed_lyrics_file_selects_the_affected_track_only(self):
        w = self.w
        self.drop(self.songs)
        w.queue.items.setCurrentRow(1)
        w.set_lyrics("second song")
        with patch.object(gui, "QTemporaryFile") as temporary:
            temp = temporary.return_value
            temp.write.return_value = len("second song")
            temp.flush.return_value = False
            temp.errorString.return_value = "lyrics write failed"
            w.go.click()
        self.assertIsNone(w.worker)
        self.assertEqual([song.error for song in w.queue.tracks], ["", "lyrics write failed", ""])
        self.assertEqual(w.queue.items.currentRow(), 1)
        self.assertEqual(w.note.full, "lyrics write failed")
        self.assertTrue(w.go.isEnabled())
        self.assertFalse(w.temp_files)

    def test_batch_failure_does_not_blame_an_unfinished_track(self):
        w = self.w
        self.drop(self.songs)
        w.go.click()
        batch = self.ready(0)
        batch.write(b"ok\n")
        self.ready(1)
        batch.write(b"fatal\n")
        self.assertTrue(batch.waitForFinished(5000))
        self.assertEqual(w.note.full, "batch failed")
        self.assertFalse(any(track.error for track in w.queue.tracks))
        self.assertEqual(w.queue.tracks[0].result, self.songs[0].with_suffix(".kyo"))
        w.go.click()
        retry = self.ready(1)
        self.assertEqual([item["index"] for item in retry.manifest["items"]], [1, 2])
        w.stop.click()
        self.assertTrue(retry.waitForFinished(5000))
        self.assertEqual(w.note.full, "Cancelled")
        self.assertFalse(any(track.error for track in w.queue.tracks))

    def test_queue_tracks_concurrent_gpu_and_export_progress(self):
        w = self.w
        self.drop(self.songs)
        w.go.click()
        batch = self.ready(0)
        w._batch_event(0, {"progress": 80, "message": "Создаю видео"})
        w._batch_event(1, {"progress": 40, "message": "Отделяю вокал от музыки"})
        self.assertEqual(w.queue.overall_percent(), 40)
        self.assertIn("80%", w.queue.items.item(0).text())
        self.assertIn("40%", w.queue.items.item(1).text())
        self.assertEqual(w.queue.items.currentRow(), 0)
        self.assertEqual(w.bar.value(), 80)
        self.assertEqual(w.lyrics_note.full, "One.txt")
        w._batch_event(0, {"progress": 100, "message": "Караоке готово"})
        w._batch_event(0, {"result": str(self.songs[0].with_suffix(".kyo"))})
        self.assertEqual(w.queue.active, 1)
        self.assertEqual(w.queue.items.currentRow(), 1)
        self.assertEqual(w.audio.song, self.songs[1])
        self.assertIn("Two", w.windowTitle())
        self.assertEqual(w.bar.value(), 40)
        self.assertEqual(w.queue.overall.value(), 46)
        self.assertEqual(w.lyrics_note.full, "Automatic transcription")
        w.ui_select.setCurrentText("RU")
        self.assertIn("2/3   40%   Отделяю вокал от музыки", w.note.full)
        w.stop.click()
        self.assertTrue(batch.waitForFinished(5000))
        self.assertEqual(w.note.full, "Создание отменено")
        self.assertEqual(w.queue.tracks[0].result, self.songs[0].with_suffix(".kyo"))
        self.assertFalse(w.queue.active_tracks)

    def test_queue_auto_pairs_and_drops_lrc_lyrics(self):
        w = self.w
        lrc = self.songs[1].with_suffix(".lrc")
        lrc.write_text("[00:05.00] Line one\n", encoding="utf-8")
        self.songs[1].with_suffix(".txt").touch()
        (self.root / "lyrics.lrc").touch()
        self.drop(self.songs)
        self.assertEqual([s.lyrics for s in w.queue.tracks],
                         [self.songs[0].with_suffix(".txt"), lrc, None])
        w.go.click()
        batch = self.ready(0)
        self.assertEqual(batch.manifest["items"][1]["lyrics"], str(lrc))
        batch.write(b"ok\n")
        self.ready(1)
        self.assertEqual(w.lyrics_note.full, lrc.name)
        w.ui_select.setCurrentText("RU")
        self.assertEqual(w.lyrics_note.full, lrc.name)
        w.stop.click()
        self.assertTrue(batch.waitForFinished(5000))
        w.queue.clear.click()
        self.drop([self.songs[2], lrc])
        self.assertEqual(w.lyrics, lrc)

    def test_redropping_a_queued_song_with_lrc_updates_only_that_song(self):
        self.drop(self.songs)
        queue = self.w.queue
        queue.items.setCurrentRow(2)
        last_result = self.songs[2].with_suffix(".kyo")
        queue.tracks[2].result = last_result
        lrc = self.root / "new.lrc"
        lrc.write_text("[00:01] New line\n", encoding="utf-8")
        self.drop([self.songs[0], lrc])
        self.assertEqual([track.lyrics for track in queue.tracks], [lrc, None, None])
        self.assertEqual(queue.tracks[2].result, last_result)
        self.assertEqual(queue.items.currentRow(), 0)
        self.assertEqual(self.w.lyrics_note.full, lrc.name)

    def test_pasted_timestamps_survive_the_temporary_batch_file(self):
        from karaoke.alignment import read_lyrics_document

        self.drop(self.songs)
        self.w.set_lyrics("[00:01.25]Раз\n[00:03.50]Два")
        self.w.go.click()
        batch = self.ready(0)
        temp = Path(batch.manifest["items"][0]["lyrics"])
        self.assertEqual([line.start_ms for line in read_lyrics_document(temp).timed_lines], [1250, 3500])
        self.w.stop.click()
        self.assertTrue(batch.waitForFinished(5000))
        self.assertFalse(temp.exists())

    def test_shared_lrc_is_used_only_in_a_single_song_folder(self):
        folder = self.root / "solo"
        folder.mkdir()
        song = folder / "first.mp3"
        song.touch()
        shared = folder / "lyrics.lrc"
        shared.touch()
        (folder / "lyrics.txt").touch()
        self.assertEqual(gui.adjacent_lyrics(song), shared)
        (folder / "second.mp3").touch()
        self.assertIsNone(gui.adjacent_lyrics(song))
        with patch.object(gui.QMessageBox, "warning") as warn:
            self.drop([*self.songs, shared], accepted=False)
        self.assertIn("LRC", warn.call_args.args[2])
