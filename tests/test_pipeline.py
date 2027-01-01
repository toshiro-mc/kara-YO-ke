import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from imageio_ffmpeg import get_ffmpeg_exe
import numpy as np

from karaoke import i18n
from karaoke.__main__ import main, parser
from karaoke.alignment import Lyric, parse_lyrics, read_lyrics, word_times
from karaoke.audio import metadata, save_wav
from karaoke.pipeline import BatchItem, _PreparedSong, _publish, _workspace, convert_batch, rerender
from karaoke.recognition import _padding_artifact, vocal_sections
from karaoke.timeline import Project, Word


class TextTests(unittest.TestCase):
    def test_sections_and_repeats(self):
        text = "[Куплет 2]:\nРаз, два\n[Припев]:\nРаз — два!\n[Chorus] Раз — два!\n"
        expected = [Lyric("Раз,"), Lyric("два", True)] + [Lyric("Раз —"), Lyric("два!", True)] * 2
        for codec in ["utf-8-sig", "cp1251", "utf-16"]:
            with tempfile.TemporaryDirectory() as root:
                path = Path(root) / "слова.txt"
                path.write_bytes(text.encode(codec))
                self.assertEqual(read_lyrics(path), expected)

    def test_empty_lyrics(self):
        with self.assertRaises(ValueError):
            parse_lyrics("[Куплет 1]:\n[Припев]")

    def test_title_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Группа — Название.wav"
            self.assertEqual(metadata(path), ("Название", "Группа"))
            save_wav(path, np.zeros((2, 4410)))
            self.assertEqual(metadata(path), ("Название", "Группа"))

    def test_audio_metadata(self):
        title = "Тема #2; X=Y \\ дубль\nдва"
        with tempfile.TemporaryDirectory() as folder:
            for ext, artist in [("mp3", "Дуэт №1"), ("ogg", "")]:
                with self.subTest(ext=ext):
                    path = Path(folder) / f"Группа — Название.{ext}"
                    subprocess.run([
                        get_ffmpeg_exe(), "-nostdin", "-v", "error", "-f", "lavfi",
                        "-i", "anullsrc=d=0.1", "-metadata", f"title={title}",
                        "-metadata", f"artist={artist}", str(path),
                    ], check=True)
                    self.assertEqual(metadata(path), (title, artist or "Группа"))

    def test_breaks_and_long_window(self):
        voice = np.zeros(16000 * 48, dtype=np.float32)
        voice[16000 * 5:16000 * 9] = 0.1
        voice[16000 * 15:16000 * 46] = 0.2
        windows = vocal_sections(voice)
        self.assertEqual(len(windows), 3)
        self.assertLessEqual(windows[0][0], 5 * 50)
        self.assertLess(windows[0][1], 10 * 50)
        self.assertEqual(windows[1][1], windows[2][0])
        self.assertTrue(all(b - a <= 1200 for a, b in windows))

    def test_padding_does_not_turn_a_solo_into_captions(self):
        voice = np.zeros(7 * 16000, dtype=np.float32)
        voice[4000:7200] = 0.03
        padded = [{"end": 29.98}]
        self.assertTrue(_padding_artifact("This is an invented caption", padded, voice))
        self.assertFalse(_padding_artifact("Да!", padded, voice))
        self.assertFalse(_padding_artifact("Есть слова", [{"end": 5.2}], voice))
        voice[16000:54000] = 0.15
        self.assertFalse(_padding_artifact("This phrase has a vocal", padded, voice))


class PublicationTests(unittest.TestCase):
    def test_video_label_language_in_cli(self):
        for action in ("convert", "render"):
            self.assertIsNone(parser().parse_args([action, "input"]).label_language)
            for code in ("en", "ru"):
                args = parser().parse_args([action, "input", "--label-language", code])
                self.assertEqual(args.label_language, code)

    def test_saved_label_language_and_one_off_override_for_old_and_new_projects(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data = root / "Тест.karaoke"
            data.mkdir()
            source = data / "project.json"
            (data / "instrumental.wav").touch()
            self.enterContext(patch.object(i18n, "SETTINGS", root / "settings.json"))
            i18n.save_settings(ui_language="ru", label_language="en")
            project = Project("Тест", "", 15_000, [Word("Тут", 12_000, 13_000)], label_language="ru")
            project.save(source)

            def fake_render(project, audio, images, destination, work, progress):
                destination.touch()

            with patch("karaoke.pipeline.render", side_effect=fake_render) as render:
                for legacy, expected in [(False, "ru"), (True, "en")]:
                    if legacy:
                        raw = json.loads(source.read_text(encoding="utf-8"))
                        del raw["label_language"]
                        source.write_text(json.dumps(raw), encoding="utf-8")
                    original = source.read_bytes()
                    other = "ru" if expected == "en" else "en"
                    for override in (None, other, None):
                        rerender(data, None, None, lambda *_: None, label_language=override)
                        self.assertEqual(render.call_args.args[0].label_language, override or expected)
                        self.assertEqual(source.read_bytes(), original)
                        self.assertEqual(i18n.load_label_language(), "en")

    def test_interrupted_job_cleans_stage(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with self.assertRaises(KeyboardInterrupt):
                with _workspace(root) as work:
                    (work / "video.mp4").write_bytes(b"partial")
                    raise KeyboardInterrupt
            self.assertEqual(list(root.iterdir()), [])

    @unittest.skipUnless(sys.platform == "win32", "Windows ACL inheritance")
    def test_published_results_inherit_destination_permissions(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with _workspace(root) as work:
                (work / "video.mp4").touch()
                (work / "project").mkdir()
                (work / "project" / "project.json").touch()
                (work / "project" / "instrumental.wav").touch()
                _publish(work, root, "test", True)
                subprocess.run([
                    "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference='Stop'; "
                    "foreach ($item in (Get-ChildItem -Force -Recurse)) { "
                    "if ($item.GetAccessControl().AreAccessRulesProtected) "
                    "{ throw $item.FullName } }",
                ], cwd=root, check=True)


class TimingTests(unittest.TestCase):
    def test_outlier_across_silence_and_long_vowel(self):
        def span(frame):
            return SimpleNamespace(start=frame, end=frame + 1, score=0.7)

        db = np.full(120, -60.0)
        db[0:20] = -12
        db[78:102] = -12
        words = word_times([Lyric("Да"), Lyric("нет", True)],
                           [[span(1), span(8), span(74)], [span(78), span(88), span(91)]], db, 2400)
        self.assertEqual(words, [Word("Да", 20, 400), Word("нет", 1560, 2040, True)])

    def test_interjection_after_sustained_vowel_and_silence(self):
        def span(frame, score):
            return SimpleNamespace(start=frame, end=frame + 1, score=score)

        # A low-confidence consonant was assigned to the preceding vowel.
        # The real onset is three frames before the high-confidence vowel.
        levels = np.full(800, -65.0)
        levels[:620] = -15
        levels[750:770] = -17
        words = word_times(
            [Lyric("А-а-а", True), Lyric("Эй!", True)],
            [[span(1, .6), span(42, .2), span(57, .2)], [span(75, .04), span(753, .71)]],
            levels, 16000,
        )
        self.assertEqual(words[0].end_ms, 12400)
        self.assertEqual(words[1].start_ms, 15000)
        self.assertEqual(words[1].end_ms, 15400)

    def test_note_crosses_short_dips_but_stops_before_echo(self):
        def span(frame):
            return SimpleNamespace(start=frame, end=frame + 1, score=0.6)

        levels = np.full(350, -15.0)
        levels[40:43] = -45
        levels[88:90] = -39
        levels[245:272] = -29
        levels[272:300] = -60
        words = word_times([Lyric("Пой", True), Lyric("со")],
                           [[span(0), span(5), span(301)], [span(305), span(316)]], levels, 7000)
        self.assertEqual(words[0].end_ms, 4900)
        self.assertEqual(words[1].start_ms, 6100)

    def test_vocalise_covers_continuous_sound_without_crossing_rest(self):
        def span(frame):
            return SimpleNamespace(start=frame, end=frame + 1, score=0.6)

        levels = np.full(220, -14.0)
        levels[20:40] = -60
        words = word_times([Lyric("И"), Lyric("О-о-о-о")],
                           [[span(1)], [span(110), span(120), span(130), span(140)]], levels, 4395)
        self.assertEqual(words[0].end_ms, 400)
        self.assertEqual(words[1].start_ms, 800)
        self.assertEqual(words[1].end_ms, 4395)

    def test_bad_timing(self):
        for words in ([Word("Я", 50, 50)], [Word("Я", -1, 200)], [Word("Я", 50, 501)],
                      [Word("Я", 100, 301), Word("ты", 300, 450)]):
            with self.assertRaises(ValueError):
                Project("Проверка", "", 500, words)

    def test_rebuild_edited_project_offline(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data = root / "Тест.karaoke"
            data.mkdir()
            source = data / "project.json"
            project = Project("Тест", "", 1000, [Word("Тут", 100, 900, True)])
            project.save(source)
            self.assertEqual(Project.load(source), project)
            edited = json.loads(source.read_text(encoding="utf-8"))
            edited["words"][0]["start_ms"] = 400
            source.write_text(json.dumps(edited), encoding="utf-8")
            self.assertEqual(Project.load(source).pad_ms, 8600)
            save_wav(data / "instrumental.wav", np.zeros((2, 44100)))
            old = root / "Тест (монтаж).mp4"
            old.write_bytes(b"old")
            with patch("karaoke.pipeline.separate", side_effect=AssertionError):
                video = rerender(source, None, None, lambda *_: None)
            self.assertNotEqual(video, old)
            self.assertEqual(old.read_bytes(), b"old")
            self.assertTrue(video.is_file())
            self.assertGreater(video.stat().st_size, 1000)

    def test_actual_cli_cancel_does_not_block_imports(self):
        with subprocess.Popen(
            [sys.executable, "-m", "karaoke", "convert", "missing.mp3", "--json-progress"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        ) as process:
            try:
                process.stdin.write(b"cancel\n")
                process.stdin.flush()
                self.assertEqual(process.wait(timeout=15), 130)
            finally:
                if process.poll() is None:
                    process.kill()


class BatchPipelineTests(unittest.TestCase):
    def _run_cli(self, root, entries, device="cpu", cancel=False):
        manifest = root / "batch.json"
        manifest.write_text(json.dumps({"items": entries}), encoding="utf-8")
        argv = ["karaoke", "batch", str(manifest), "--json-progress"]
        with io.TextIOWrapper(io.BytesIO(), encoding="utf-8") as stdout, \
                patch.object(sys, "stdout", stdout), patch.object(sys, "argv", argv), \
                patch("karaoke.pipeline._device", return_value=device), \
                patch("karaoke.__main__._cancelled", return_value=cancel):
            code = main()
            stdout.seek(0)
            return code, [json.loads(line) for line in stdout]

    def test_batch_continues_after_workspace_error_and_reports_failed_row(self):
        for device in ("cpu", "cuda"):
            with self.subTest(device=device), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                blocked = root / "file"
                blocked.write_bytes(b"keep")
                entries = [
                    {"index": row, "source": f"{row}.wav", "output_dir": str(output)}
                    for row, output in [(2, root), (5, blocked), (8, root)]
                ]

                def prepare(source, work, *args, **kwargs):
                    return self._prepared(source, work)

                def finalize(prepared, work, output, fmt, progress):
                    out = output / f"{prepared.project.title}.{fmt}"
                    (work / "export").touch()
                    (work / "export").rename(out)
                    return out

                with patch("karaoke.pipeline._prepare_song", side_effect=prepare), \
                        patch("karaoke.pipeline._finalize_song", side_effect=finalize):
                    code, events = self._run_cli(root, entries, device)
                self.assertEqual(code, 1)
                self.assertEqual(events[-1], {"batch_done": True})
                self.assertEqual([e["index"] for e in events if "error" in e], [5])
                self.assertEqual([e["index"] for e in events if "result" in e], [2, 8])
                self.assertTrue(all(Path(e["result"]).exists() for e in events if "result" in e))
                self.assertEqual(blocked.read_bytes(), b"keep")
                self.assertEqual(list(root.glob(".karaoke-*")), [])

    def test_batch_exit_codes_and_completion_marker(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            entries = [{"source": "one.wav", "output_dir": str(root)}]
            with patch("karaoke.pipeline._prepare_song"), \
                    patch("karaoke.pipeline._finalize_song", return_value=root / "one.mp4"):
                code, events = self._run_cli(root, entries)
                self.assertEqual(code, 0)
                self.assertEqual(events[-1], {"batch_done": True})
                self.assertEqual(self._run_cli(root, entries, cancel=True), (130, []))
            code, events = self._run_cli(root, [])
            self.assertEqual(code, 1)
            self.assertIn("error", events[0])

    def _items(self, root: Path, names: tuple[str, ...]) -> list[BatchItem]:
        items = []
        for name in names:
            source = root / f"{name}.mp3"
            source.touch()
            items.append(BatchItem(source=source, output=root, lyrics=None, images=[],
                                   language="auto", model="turbo"))
        return items

    def _prepared(self, source: Path, work: Path) -> _PreparedSong:
        project = Project(source.stem, "", 1000, [Word("A", 100, 500)])
        return _PreparedSong(project, work / "instrumental.wav", [], f"{source.stem} (караоке)", None)

    def test_convert_batch_cpu_stays_strictly_sequential(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            items = self._items(root, ("one", "two", "three"))
            events = []

            def fake_prepare(source, work, *args, **kwargs):
                events.append(("prepare_start", source.stem))
                events.append(("prepare_end", source.stem))
                return self._prepared(source, work)

            def fake_finalize(prepared, work, output, fmt, progress):
                name = prepared.project.title
                events.append(("export_start", name))
                out = output / f"{name}.{fmt}"
                out.touch()
                events.append(("export_end", name))
                return out

            done = []
            with patch("karaoke.pipeline._prepare_song", side_effect=fake_prepare), \
                    patch("karaoke.pipeline._finalize_song", side_effect=fake_finalize):
                results = convert_batch(
                    items, lambda *_: None, lambda i, r, e: done.append((i, r, e)), device="cpu",
                )

            expected = []
            for name in ("one", "two", "three"):
                expected.extend([
                    ("prepare_start", name), ("prepare_end", name),
                    ("export_start", name), ("export_end", name),
                ])
            self.assertEqual(events, expected)
            self.assertEqual([r[0].stem for r in results], ["one", "two", "three"])
            self.assertEqual([p.name for p in root.glob(".karaoke-*")], [])

    def test_convert_batch_gpu_overlaps_ai_and_export_lanes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            items = self._items(root, ("one", "two", "three"))
            export_started = threading.Event()
            second_prepare_started = threading.Event()
            overlap_observed = False
            in_prepare = 0
            in_export = 0
            max_prepare = 0
            max_export = 0
            state_lock = threading.Lock()

            def fake_prepare(source, work, *args, **kwargs):
                nonlocal in_prepare, max_prepare, overlap_observed
                with state_lock:
                    in_prepare += 1
                    max_prepare = max(max_prepare, in_prepare)
                try:
                    if source.stem == "two":
                        self.assertTrue(export_started.wait(timeout=3.0),
                                        "Track 0 export did not start before track 1 prepare")
                        overlap_observed = True
                        second_prepare_started.set()
                    return self._prepared(source, work)
                finally:
                    with state_lock:
                        in_prepare -= 1

            def fake_finalize(prepared, work, output, fmt, progress):
                nonlocal in_export, max_export
                with state_lock:
                    in_export += 1
                    max_export = max(max_export, in_export)
                try:
                    if prepared.project.title == "one":
                        export_started.set()
                        self.assertTrue(second_prepare_started.wait(timeout=3.0),
                                        "Track 1 prepare did not overlap with track 0 export")
                    out = output / f"{prepared.project.title}.{fmt}"
                    out.touch()
                    return out
                finally:
                    with state_lock:
                        in_export -= 1

            with patch("karaoke.pipeline._prepare_song", side_effect=fake_prepare), \
                    patch("karaoke.pipeline._finalize_song", side_effect=fake_finalize):
                results = convert_batch(items, lambda *_: None, lambda *_: None, device="cuda")

            self.assertTrue(overlap_observed)
            self.assertEqual(max_prepare, 1)
            self.assertEqual(max_export, 1)
            self.assertEqual([r[0].stem for r in results], ["one", "two", "three"])
            self.assertEqual([p.name for p in root.glob(".karaoke-*")], [])

    def test_failed_result_callback_stops_producer_and_cleans_staged_files(self):
        for device in ("cpu", "cuda"):
            with self.subTest(device=device), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                items = self._items(root, ("one", "two", "three", "four"))
                calls = []
                timed_out = threading.Event()

                def fail(index, result, error):
                    calls.append(index)
                    raise BrokenPipeError("closed")

                # Bound the wait even if a failed consumer leaves the handoff full.
                timer = threading.Timer(3, timed_out.set)
                timer.start()
                try:
                    with patch("karaoke.pipeline._prepare_song"), \
                            patch("karaoke.pipeline._finalize_song", return_value=root / "one.mp4"), \
                            self.assertRaisesRegex(BrokenPipeError, "closed"):
                        convert_batch(items, lambda *_: None, fail,
                                      device=device, is_cancelled=timed_out.is_set)
                finally:
                    timer.cancel()
                self.assertFalse(timed_out.is_set())
                self.assertEqual(calls, [0])
                self.assertEqual(list(root.glob(".karaoke-*")), [])

    def test_convert_batch_isolates_failures_and_cleans_up_on_cancel(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            items = self._items(root, ("ok1", "bad_ai", "bad_export", "ok2"))

            def fake_prepare(source, work, *args, **kwargs):
                if source.stem == "bad_ai":
                    raise ValueError("ai failed")
                return self._prepared(source, work)

            def fake_finalize(prepared, work, output, fmt, progress):
                if prepared.project.title == "bad_export":
                    raise RuntimeError("export failed")
                out = output / f"{prepared.project.title}.{fmt}"
                out.touch()
                return out

            with patch("karaoke.pipeline._prepare_song", side_effect=fake_prepare), \
                    patch("karaoke.pipeline._finalize_song", side_effect=fake_finalize):
                results = convert_batch(items, lambda *_: None, lambda *_: None, device="cuda")

            self.assertEqual(results[0][0].stem, "ok1")
            self.assertEqual(results[1], (None, "ai failed"))
            self.assertEqual(results[2], (None, "export failed"))
            self.assertEqual(results[3][0].stem, "ok2")
            self.assertEqual([p.name for p in root.glob(".karaoke-*")], [])

            # Verify cancellation cleans all staged workspaces on GPU pipeline.
            cancel_flag = threading.Event()

            def cancel_prepare(source, work, *args, **kwargs):
                progress = args[5]
                progress(10, "Отделяю вокал от музыки")
                if source.stem == "bad_ai":
                    cancel_flag.set()
                    progress(20, "Отделяю вокал от музыки")
                return self._prepared(source, work)

            def slow_finalize(prepared, work, output, fmt, progress):
                for step in range(10):
                    progress(55 + step, "Создаю видео")
                out = output / f"{prepared.project.title}.{fmt}"
                out.touch()
                return out

            with patch("karaoke.pipeline._prepare_song", side_effect=cancel_prepare), \
                    patch("karaoke.pipeline._finalize_song", side_effect=slow_finalize):
                with self.assertRaises(KeyboardInterrupt):
                    convert_batch(
                        items, lambda *_: None, lambda *_: None,
                        is_cancelled=cancel_flag.is_set, device="cuda",
                    )
            self.assertEqual([p.name for p in root.glob(".karaoke-*")], [])
