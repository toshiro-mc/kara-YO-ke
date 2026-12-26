"""Headless tests of the desktop workflow. Never launches a real conversion."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import QMimeData, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QDropEvent

from karaoke import gui


class SystemLanguageTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Requires Windows display language API")
    def test_windows_display_language(self):
        for language_id, expected in [(0x0419, "ru"), (0x0819, "ru"), (0x0409, "en"), (0x0407, "en")]:
            with self.subTest(language_id=language_id), patch(
                "ctypes.windll.kernel32.GetUserDefaultUILanguage", return_value=language_id
            ):
                self.assertEqual(gui.i18n.system_language(), expected)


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
        self.settings = Path(folder.name) / ".tools/settings.json"
        self.enterContext(patch.object(gui.i18n, "SETTINGS", self.settings))
        self.system_language = self.enterContext(patch.object(gui.i18n, "system_language", return_value="en"))
        self.window = gui.Window()
        self.addCleanup(self.window.close)

    def test_russian_system_and_previously_saved_interface_choice(self):
        self.system_language.return_value = "ru"
        first = gui.Window()
        self.addCleanup(first.close)
        self.assertEqual((first.ui_select.currentText(), first.label_language), ("RU", "ru"))
        self.assertEqual(first.language, "auto")
        self.settings.parent.mkdir()
        self.settings.write_text('{"ui_language":"en"}')
        restored = gui.Window()
        self.addCleanup(restored.close)
        self.assertEqual((restored.ui_language, restored.label_language), ("en", "ru"))

    def test_ui_language_default_switch_and_restore(self):
        w = self.window
        self.assertEqual(w.ui_select.currentData(), "en")
        self.assertEqual(w.windowTitle(), "Karaoke")
        self.assertEqual(w.go.text().strip(), "Create karaoke")
        self.assertFalse(self.settings.exists())
        w.select_song(self.song)
        w.language, w.model = "it", "small"
        w.output = self.song.parent
        w.images = [self.song.with_suffix(".jpg"), self.song.with_suffix(".png")]
        w.lyrics = "Вручную"
        w.refresh()
        self.assertEqual(w.back_note.full, "Slideshow · 2 photos")
        w.ui_select.setCurrentText("RU")
        self.assertEqual(w.windowTitle(), "Караоке")
        self.assertEqual(w.lyrics_note.full, "Текст вставлен")
        self.assertEqual(w.go.text().strip(), "Создать караоке")
        self.assertEqual(json.loads(self.settings.read_text())["ui_language"], "ru")
        restored = gui.Window()
        self.addCleanup(restored.close)
        self.assertEqual(restored.ui_select.currentText(), "RU")
        self.assertEqual(restored.label_language, "en")
        self.assertEqual(restored.language, "auto")
        restored.close()
        w.ui_select.setCurrentText("EN")
        self.assertEqual(w.audio.song, self.song)
        self.assertEqual((w.language, w.model), ("it", "small"))
        self.assertEqual(w.output, self.song.parent)
        self.assertEqual(w.lyrics, "Вручную")
        self.assertEqual(w.audio.accessibleName(), "Replace Песня.mp3")
        self.assertEqual(w.back_note.full, "Slideshow · 2 photos")
        self.assertEqual(gui.i18n.load_language(), "en")

    def test_settings_dialog_translates_labels_without_changing_song_language(self):
        w = self.window
        w.language = "ru"
        for choice, expected in [("EN", ("Settings", "Russian", 2)), ("RU", ("Настройки", "Русский", 2))]:
            w.ui_select.setCurrentText(choice)
            labels = []

            def read_dialog():
                dialog = self.app.activeModalWidget()
                combos = dialog.findChildren(gui.QComboBox)
                labels.extend((dialog.windowTitle(), combos[0].currentText(), len(combos)))
                dialog.accept()

            QTimer.singleShot(0, read_dialog)
            w.configure()
            self.assertEqual(tuple(labels), expected)
            self.assertEqual(w.language, "ru")

    def test_video_label_selector_and_preview_are_on_main_screen(self):
        w = self.window
        w.show()
        self.assertTrue(w.label_select.isVisible())
        self.assertEqual(w.label_select.accessibleName(), "Video label language")
        self.assertEqual(w.label_select.currentText(), "English")
        self.assertEqual(w.label_note.full, "Intro · Instrumental break")
        w.ui_select.setCurrentText("RU")
        self.assertEqual(w.label_select.accessibleName(), "Язык надписей")
        self.assertEqual(w.label_select.currentText(), "Английский")
        self.assertEqual(w.label_note.full, "Intro · Instrumental break")
        w.label_select.setCurrentText("Русский")
        self.assertEqual(w.label_note.full, "Вступление · Проигрыш")
        w.ui_select.setCurrentText("EN")
        self.assertEqual(w.label_select.currentText(), "Russian")
        self.assertEqual(w.label_note.full, "Вступление · Проигрыш")
        self.assertEqual(w.language, "auto")

    def test_restore_conversion_settings_but_no_song_or_pasted_text(self):
        w = self.window

        def choose_options():
            dialog = self.app.activeModalWidget()
            for combo, value in zip(dialog.findChildren(gui.QComboBox), ("it", "small")):
                combo.setCurrentIndex(combo.findData(value))
            dialog.accept()

        QTimer.singleShot(0, choose_options)
        w.configure()
        w.label_select.setCurrentText("Russian")
        w.select_song(self.song)
        w.lyrics = "Вставленный текст"
        with patch.object(gui.QFileDialog, "getExistingDirectory", return_value=str(self.song.parent)):
            w.destination()
        w.close()
        self.system_language.return_value = "ru"
        restored = gui.Window()
        self.addCleanup(restored.close)
        self.assertEqual((restored.ui_language, restored.label_language), ("en", "ru"))
        self.assertEqual((restored.language, restored.model), ("it", "small"))
        self.assertIsNone(restored.audio.song)
        self.assertIsNone(restored.lyrics)
        self.assertFalse(restored.go.isEnabled())
        self.assertEqual(restored.output, self.song.parent)
        stored = self.settings.read_text(encoding="utf-8")
        self.assertNotIn(self.song.name, stored)
        self.assertNotIn(w.lyrics, stored)
        restored.reset_directory.click()
        self.assertTrue(restored.reset_directory.isHidden())
        self.assertIsNone(gui.i18n.load_settings()["output"])

    def test_cancel_settings_with_lyrics_keeps_label_language(self):
        w = self.window
        w.lyrics = "Sample"
        enabled = []

        def cancel():
            dialog = self.app.activeModalWidget()
            model = dialog.findChildren(gui.QComboBox)[-1]
            enabled.append(model.isEnabled())
            dialog.reject()

        QTimer.singleShot(0, cancel)
        w.configure()
        self.assertEqual(enabled, [False])
        self.assertTrue(w.label_select.isEnabled())
        self.assertEqual(w.label_language, "en")
        self.assertFalse(self.settings.exists())

    def test_bad_preferences_and_missing_paths(self):
        self.settings.parent.mkdir()
        self.settings.write_text(json.dumps({
            "ui_language": "xx", "label_language": [], "song_language": {}, "model": "bad",
            "output": str(self.song.parent / "missing"), "images": [None, "missing.png", str(self.song)]
        }))
        w = gui.Window()
        self.addCleanup(w.close)
        self.assertEqual((w.ui_language, w.label_language, w.language, w.model), ("en", "en", "auto", "turbo"))
        self.assertEqual(w.images, [])
        self.assertIsNone(w.output)

    def test_settings_and_error_translation(self):
        self.settings.parent.mkdir()
        self.settings.write_text("invalid json")
        self.assertEqual(gui.i18n.load_language(), "en")
        self.assertEqual(self.window.t("Не удалось открыть изображение «Караоке.png»."),
                         "Could not open image “Караоке.png”.")
        self.assertEqual(self.window.t("Загружаю модель Mel-Band RoFormer (попытка 2/3) · 8%"),
                         "Downloading Mel-Band RoFormer (attempt 2/3) · 8%")
        self.assertEqual(self.window.t("Не удалось загрузить модель MMS. Загрузка прервалась."),
                         "Could not download MMS. Download interrupted.")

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
        for path in images:
            gui.default_background(96, 54).save(path)
        files = QMimeData()
        files.setUrls([QUrl.fromLocalFile(str(path)) for path in [*images, self.song, text]])
        drop = QDropEvent(QPointF(), Qt.DropAction.CopyAction, files, Qt.MouseButton.LeftButton,
                          Qt.KeyboardModifier.NoModifier)
        self.window.dropEvent(drop)
        self.assertEqual(self.window.images, images)
        self.assertEqual(self.window.lyrics, text)
        restored = gui.Window()
        self.addCleanup(restored.close)
        self.assertEqual(restored.images, images)
        self.assertIsNone(restored.audio.song)
        self.assertIsNone(restored.lyrics)
        self.assertNotIn(text.name, self.settings.read_text(encoding="utf-8"))
        with patch.object(gui, "edit_images", return_value=images[::-1]):
            restored.backgrounds()
        self.assertEqual(gui.i18n.load_settings()["images"], list(map(str, images[::-1])))
        with patch.object(gui, "edit_images", return_value=[]):
            restored.backgrounds()
        self.assertEqual(gui.i18n.load_settings()["images"], [])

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
print(json.dumps(dict(progress=54, message='Сверяю слова с вокалом · CPU')), flush=True)
if sys.stdin.readline().strip() == 'cancel':
    sys.exit(1)
print(json.dumps(dict(result='video.mp4')), flush=True)
"""])

        self.window.select_song(self.song)
        self.window.lyrics = "Строка один\nСтрока два"
        self.window.label_select.setCurrentText("Russian")
        self.window.refresh()
        with patch.object(gui, "QProcess", FakeConverter), patch.object(gui.QMessageBox, "warning") as warn:
            self.window.start()
            proc = self.window.worker
            try:
                self.assertTrue(proc.waitForReadyRead(5000))
                self.assertEqual(proc.args[proc.args.index("--label-language") + 1], "ru")
                self.assertEqual(proc.args[proc.args.index("--language") + 1], "auto")
                self.assertEqual(self.window.bar.value(), 54)
                self.assertEqual(self.window.note.full, "54%   Aligning lyrics with vocals · CPU")
                self.window.ui_select.setCurrentText("RU")
                self.assertEqual(self.window.note.full, "54%   Сверяю слова с вокалом · CPU")
                self.assertTrue(self.window.go.isHidden())
                self.assertEqual(self.window.bar.value(), 54)
                self.window.ui_select.setCurrentText("EN")
                self.assertFalse(self.window.audio.isEnabled())
                self.assertFalse(self.window.label_select.isEnabled())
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
                self.assertTrue(self.window.label_select.isEnabled())
                warn.assert_not_called()
            finally:
                if proc.state() != gui.QProcess.ProcessState.NotRunning:
                    proc.kill()
                    proc.waitForFinished(5000)

    def test_convert_with_pasted_text(self):
        self.run_worker(False)
        self.assertEqual(self.window.result, Path("video.mp4"))
        self.assertEqual(self.window.note.full, "Video ready")
        self.window.ui_select.setCurrentText("RU")
        self.assertEqual(self.window.note.full, "Видео готово")
        self.assertEqual(self.window.go.text().strip(), "Открыть видео")
        self.assertEqual(self.window.result, Path("video.mp4"))
        self.assertFalse(self.window.reveal.isHidden())

    def test_cancel(self):
        self.run_worker(True)
        self.assertIsNone(self.window.result)
        self.assertEqual(self.window.note.full, "Cancelled")


if __name__ == "__main__":
    unittest.main()
