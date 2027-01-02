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
from karaoke.alignment import (
    Lyric, TimedLine, _build_char_anchors, _lrc_anchors_valid, estimate_lrc_offset,
    parse_lrc, parse_lyrics, parse_lyrics_document, read_lyrics, spans, word_times,
)
from karaoke.audio import metadata, save_wav
from karaoke.pipeline import (
    BatchItem, _BuiltArtifact, _PreparedSong, _publish, _workspace, convert_batch, rerender,
)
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

    def test_lrc_parsing_handles_timestamps_repeats_metadata_and_word_tags(self):
        lrc = (
            "[ar:Artist]\n"
            "[ti:Title]\n"
            "[offset:500]\n"
            "[00:05.50][00:20.50] <00:05.50>Chorus <00:06.00>line\n"
            "[00:09.50]\n"
            "[00:10.50] ♪\n"
            "[00:12.50] Verse word\n"
        )
        doc = parse_lyrics_document(lrc)
        self.assertIsNotNone(doc.timed_lines)
        # Offset +500 ms shifts timestamps 500 ms earlier; lines are sorted chronologically.
        self.assertEqual([(l.start_ms, l.end_ms) for l in doc.timed_lines], [
            (5000, 9000),
            (12000, 20000),
            (20000, 32000),
        ])
        self.assertEqual([w.text for w in doc.lyrics], ["Chorus", "line", "Verse", "word", "Chorus", "line"])
        self.assertIsNone(parse_lrc("Plain lyrics\nwithout timestamps"))
        plain_doc = parse_lyrics_document("Plain lyrics\nwithout timestamps")
        self.assertIsNone(plain_doc.timed_lines)
        self.assertEqual([w.text for w in plain_doc.lyrics], ["Plain", "lyrics", "without", "timestamps"])

    def test_soft_anchored_ctc_matches_torchaudio_and_prevents_chorus_jump(self):
        import torch
        from torchaudio.pipelines import MMS_FA

        vocab = MMS_FA.get_dict()
        # 20 seconds (1000 frames) with blank dominant everywhere except two identical peaks.
        t_len = 1000
        scores = torch.full((t_len, len(vocab)), -8.0, dtype=torch.float32)
        scores[:, 0] = -0.05

        def paint_word(frame_start: int, letters: str, strength: float):
            for offset, ch in enumerate(letters):
                sl = slice(frame_start + offset * 4, frame_start + (offset + 1) * 4)
                scores[sl, 0] = -4.0
                scores[sl, vocab[ch]] = strength

        # Put the same word at t=2.0s (frame 100) and slightly stronger at t=12.0s (frame 600).
        paint_word(100, "la", -0.15)
        paint_word(600, "la", -0.02)
        scores = scores.log_softmax(dim=1)

        tokens = ["la"]
        base = spans(scores, tokens)
        dummy_anchors = (np.zeros(2, dtype=np.int32), np.full(2, t_len - 1, dtype=np.int32))
        zero_lam = spans(scores, tokens, anchors=dummy_anchors, lam_per_sec=0.0)
        self.assertEqual([(c.start, c.end) for c in base[0]], [(c.start, c.end) for c in zero_lam[0]])
        # Unconstrained alignment prefers the stronger peak at frame 600 (12s).
        self.assertGreaterEqual(base[0][0].start, 590)

        # Soft LRC anchor near t=2.4s (within +/-1.5s of frame 100) locks onto frame 100 peak
        # without distorting its exact acoustic position.
        lines = [TimedLine(start_ms=2400, end_ms=3000, lyrics=[Lyric("la", True)])]
        anchors = _build_char_anchors(lines, tokens, t_len, offset_frames=0)
        anchored = spans(scores, tokens, anchors=anchors)
        self.assertLess(abs(anchored[0][0].start - 100), 5)

    def test_estimate_lrc_offset_recovers_shift_and_rejects_mismatch(self):
        # Vocal activity from 4s..8s and 12s..16s (in 20 ms frames: 200..400, 600..800).
        db = np.full(1000, -60.0, dtype=np.float32)
        db[200:400] = -15.0
        db[600:800] = -15.0
        # Shifted LRC: 2s earlier than actual audio (needs +100 frames = +2000ms shift).
        shifted = [
            TimedLine(2000, 6000, [Lyric("a", True)]),
            TimedLine(10000, 14000, [Lyric("b", True)]),
        ]
        offset, corr, overlap = estimate_lrc_offset(shifted, db)
        self.assertAlmostEqual(offset * 20, 2000, delta=100)
        self.assertTrue(_lrc_anchors_valid(corr, overlap))

        # Completely inverted LRC (only during silence): anchors must be rejected.
        mismatched = [
            TimedLine(0, 3500, [Lyric("a", True)]),
            TimedLine(8500, 11500, [Lyric("b", True)]),
            TimedLine(16500, 19500, [Lyric("c", True)]),
        ]
        _, bad_corr, bad_overlap = estimate_lrc_offset(mismatched, db, max_shift_s=1.0)
        self.assertFalse(_lrc_anchors_valid(bad_corr, bad_overlap))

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

    if sys.platform == "win32":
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
    def test_torchaudio_cpu_alignment_keeps_repeated_letters(self):
        # Exercise the native forced_align operator on both pinned TorchAudio
        # versions, independent of GPU support. The label map needs no weights.
        import torch
        from torchaudio.pipelines import MMS_FA

        vocab = MMS_FA.get_dict()
        a, b = vocab["a"], vocab["b"]
        path = [0, a, a, 0, a, 0, b, b, 0]
        scores = torch.full((len(path), len(vocab)), -20.0)
        scores[range(len(path)), path] = 0.0
        groups = spans(scores, ["aa", "b"])
        self.assertEqual([[(span.start, span.end) for span in word] for word in groups],
                         [[(1, 3), (4, 5)], [(6, 8)]])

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
        with tempfile.TemporaryDirectory() as output, subprocess.Popen(
            [sys.executable, "-m", "karaoke", "convert", "missing.mp3", "--json-progress",
             "--output-dir", output],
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
    def _run_cli(self, root, entries, device="cpu", cancel=False, staging_dir=None):
        manifest = root / "batch.json"
        manifest.write_text(json.dumps({"items": entries}), encoding="utf-8")
        argv = ["karaoke", "batch", str(manifest), "--json-progress"]
        if staging_dir is not None:
            argv.extend(["--staging-dir", str(staging_dir)])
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

    def test_unavailable_staging_directory_reports_every_item(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            blocked = root / "file"
            blocked.write_bytes(b"keep")
            entries = [{"index": row, "source": "one.wav", "output_dir": str(root)}
                       for row in (3, 5, 9)]
            for device in ("cpu", "cuda"):
                with self.subTest(device=device):
                    code, events = self._run_cli(root, entries, device, staging_dir=blocked)
                    self.assertEqual(code, 1)
                    self.assertEqual(events[-1], {"batch_done": True})
                    self.assertEqual([e["index"] for e in events if e.get("error")], [3, 5, 9])
            self.assertEqual(blocked.read_bytes(), b"keep")

    def test_dual_outputs_share_one_prepare_and_skip_missing_source(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            staging = root / "staging"
            entries = [
                {"source": str(root / f"{name}.wav"), "output_dir": str(root / "songs"),
                 "format": "kyo", "include_vocals": True,
                 "extra_outputs": [{"format": "mp4", "output_dir": str(root / "videos")}]}
                for name in ("one", "missing", "three")
            ]
            for name in ("one", "three"):
                (root / f"{name}.wav").write_bytes(name.encode())
            entries[2].update(
                format="mp4", output_dir=str(root / "videos"), include_vocals=False,
                vocal_tracks=[-7.5, 0], extra_outputs=[{"format": "kyo", "output_dir": str(root / "songs")}],
            )

            def prepare(source, work, *args, **kwargs):
                prepared = self._prepared(source, work)
                self.assertTrue(kwargs["include_vocals"])
                return _PreparedSong(prepared.project, prepared.instrumental, [], prepared.stem, source)

            def build(project, instrumental, images, destination, work, progress, **kwargs):
                if destination.suffix == ".kyo" and project.title == "three":
                    self.assertIsNone(kwargs.get("original"))
                else:
                    self.assertTrue(kwargs["original"].is_relative_to(staging))
                    self.assertEqual(kwargs["original"].read_bytes(), project.title.encode())
                if destination.suffix == ".mp4":
                    expected = (0.0,) if project.title == "one" else (-7.5, 0.0)
                    self.assertEqual(kwargs["vocal_tracks"], expected)
                destination.write_bytes(project.title.encode())

            with patch("karaoke.pipeline._prepare_song", side_effect=prepare) as ai, \
                    patch("karaoke.pipeline.pack", side_effect=build), \
                    patch("karaoke.pipeline.render", side_effect=build):
                code, events = self._run_cli(root, entries, "cuda", staging_dir=staging)
            self.assertEqual(code, 1)
            errors = [e for e in events if "error" in e]
            self.assertEqual([e["index"] for e in errors], [1], errors)
            self.assertEqual([e["index"] for e in events if "result" in e], [0, 2])
            self.assertEqual(ai.call_count, 2)
            for name in ("one", "three"):
                for dest, fmt in (("songs", "kyo"), ("videos", "mp4")):
                    self.assertEqual((root / dest / f"{name} (караоке).{fmt}").read_bytes(), name.encode())
            self.assertEqual(list(staging.iterdir()), [])

    def test_single_mp4_batch_keeps_vocal_tracks_without_staging(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src = root / "song.wav"
            src.write_bytes(b"recording")

            def prepare(source, work, *args, **kwargs):
                self.assertTrue(kwargs["include_vocals"])
                (work / "project").mkdir()
                prep = self._prepared(source, work)
                return _PreparedSong(prep.project, prep.instrumental, [], prep.stem, source)

            def render(project, instrumental, images, destination, work, progress, **kwargs):
                self.assertEqual(kwargs["original"], src)
                self.assertEqual(kwargs["vocal_tracks"], (-7.5, 0.0))
                destination.touch()

            with patch("karaoke.pipeline._prepare_song", side_effect=prepare), \
                    patch("karaoke.pipeline.render", side_effect=render):
                code, events = self._run_cli(root, [
                    {"source": str(src), "output_dir": str(root), "include_vocals": [-7.5, 0]},
                ])
            self.assertEqual(code, 0, events)
            self.assertTrue((root / "song (караоке).mp4").is_file())
            self.assertTrue((root / "song (караоке).karaoke" / "project.json").is_file())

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
        for device in ("cuda", "mps"):
            with self.subTest(device=device):
                self._check_gpu_overlap(device)

    def _check_gpu_overlap(self, device):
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
                self.assertEqual(args[4], device)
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
                results = convert_batch(items, lambda *_: None, lambda *_: None, device=device)

            self.assertTrue(overlap_observed)
            self.assertEqual(max_prepare, 1)
            self.assertEqual(max_export, 1)
            self.assertEqual([r[0].stem for r in results], ["one", "two", "three"])
            self.assertEqual([p.name for p in root.glob(".karaoke-*")], [])

    def test_failed_result_callback_stops_producer_and_cleans_staged_files(self):
        for device, staged in (("cpu", False), ("cuda", False), ("cuda", True)):
            with self.subTest(device=device, staged=staged), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                staging = root / "staging" if staged else None
                items = self._items(root, tuple(map(str, range(10))))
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
                            patch("karaoke.pipeline._build_outputs"), \
                            patch("karaoke.pipeline._publish_artifacts", return_value=root / "one.mp4"), \
                            self.assertRaisesRegex(BrokenPipeError, "closed"):
                        convert_batch(items, lambda *_: None, fail,
                                      device=device, staging_dir=staging, is_cancelled=timed_out.is_set)
                finally:
                    timer.cancel()
                self.assertFalse(timed_out.is_set())
                self.assertEqual(calls, [0])
                self.assertEqual(list(root.rglob(".karaoke-*")), [])

    def test_cancel_during_staged_copy_cleans_all_workspaces(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            items = self._items(root, ("one", "two", "three"))
            items[0].source.write_bytes(b"several chunks")
            staging = root / "staging"
            cancelled = threading.Event()

            def cancel_during_copy():
                if threading.current_thread().name == "karaoke-prefetch":
                    if any(staging.glob(".karaoke-*/input/one.mp3")):
                        cancelled.set()
                return cancelled.is_set()

            with patch("karaoke.pipeline._COPY_CHUNK", 2), \
                    patch("karaoke.pipeline._prepare_song") as prepare, self.assertRaises(KeyboardInterrupt):
                convert_batch(items, lambda *_: None, lambda *_: None, device="cuda",
                              staging_dir=staging, is_cancelled=cancel_during_copy)
            prepare.assert_not_called()
            self.assertEqual(list(staging.iterdir()), [])
            self.assertEqual(items[0].source.read_bytes(), b"several chunks")

    def test_convert_batch_isolates_failures_and_cleans_up_on_cancel(self):
        for device in ("cuda", "mps"):
            with self.subTest(device=device):
                self._check_gpu_cancellation(device)

    def _check_gpu_cancellation(self, device):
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
                results = convert_batch(items, lambda *_: None, lambda *_: None, device=device)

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
                        is_cancelled=cancel_flag.is_set, device=device,
                    )
            self.assertEqual([p.name for p in root.glob(".karaoke-*")], [])

    def test_convert_batch_staging_dir_overlaps_three_lanes_and_publishes_extra_outputs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            staging = root / "staging"
            kyo_dir = root / "kyo"
            mp4_dir = root / "videos"
            items = []
            for name in ("one", "two", "three"):
                src = root / f"{name}.mp3"
                src.write_bytes(b"audio-" + name.encode("ascii"))
                lyr = root / f"{name}.lrc"
                lyr.write_text("[00:01.00] Hi\n", encoding="utf-8")
                items.append(BatchItem(
                    source=src, output=kyo_dir, lyrics=lyr, images=[],
                    language="auto", model="turbo", output_format="kyo",
                    include_vocals=True, extra_outputs=(("mp4", mp4_dir),),
                ))

            publish_started = threading.Event()
            export_overlapped = threading.Event()
            overlap_seen = False

            def fake_prepare(source, work, lyrics, *args, **kwargs):
                self.assertEqual(work.parent.resolve(), staging.resolve())
                # Lane 0 prefetches source and lyrics into work/input on local staging.
                self.assertEqual(source.parent.resolve(), (work / "input").resolve())
                self.assertEqual(lyrics.parent.resolve(), (work / "input").resolve())
                return self._prepared(source, work)

            def fake_build(prepared, work, item, progress):
                nonlocal overlap_seen
                if prepared.project.title == "two":
                    self.assertTrue(publish_started.wait(timeout=3.0),
                                    "Track 0 publish did not start while track 1 exported")
                    overlap_seen = True
                    export_overlapped.set()
                artifacts = []
                for idx, (fmt, dest) in enumerate([(item.output_format, item.output), *item.extra_outputs]):
                    f = work / f"out_{idx}.{fmt}"
                    f.write_bytes(f"{prepared.project.title}:{fmt}".encode("utf-8"))
                    artifacts.append(_BuiltArtifact(f, None, dest, prepared.stem, fmt))
                return artifacts

            real_publish = __import__("karaoke.pipeline", fromlist=["_publish_artifacts"])._publish_artifacts

            def spy_publish(artifacts, work, progress):
                if artifacts[0].stem.startswith("one "):
                    publish_started.set()
                    self.assertTrue(export_overlapped.wait(timeout=3.0),
                                    "Track 1 export did not overlap with track 0 publish")
                return real_publish(artifacts, work, progress)

            with patch("karaoke.pipeline._prepare_song", side_effect=fake_prepare), \
                    patch("karaoke.pipeline._build_outputs", side_effect=fake_build), \
                    patch("karaoke.pipeline._publish_artifacts", side_effect=spy_publish):
                results = convert_batch(
                    items, lambda *_: None, lambda *_: None, device="cuda", staging_dir=staging,
                )

            self.assertTrue(overlap_seen)
            self.assertEqual(len(results), 3)
            self.assertEqual(sorted(p.name for p in kyo_dir.glob("*.kyo")),
                             [f"{n} (караоке).kyo" for n in ("one", "three", "two")])
            self.assertEqual(sorted(p.name for p in mp4_dir.glob("*.mp4")),
                             [f"{n} (караоке).mp4" for n in ("one", "three", "two")])
            self.assertEqual(list(mp4_dir.glob("*.karaoke")), [])
            self.assertEqual(list(staging.glob(".karaoke-*")), [])

    def test_convert_batch_cpu_with_staging_dir_stays_strictly_sequential(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            staging = root / "staging"
            out_dir = root / "out"
            items = [
                BatchItem(source=(root / f"{n}.mp3"), output=out_dir, lyrics=None, images=[],
                          language="auto", model="turbo", output_format="kyo")
                for n in ("a", "b")
            ]
            for it in items:
                it.source.touch()
            events = []

            def fake_prepare(source, work, *args, **kwargs):
                events.append(("prepare", source.stem))
                return self._prepared(source, work)

            def fake_build(prepared, work, item, progress):
                events.append(("build", prepared.project.title))
                f = work / "video.kyo"
                f.write_bytes(b"kyo")
                return [_BuiltArtifact(f, None, item.output, prepared.stem, "kyo")]

            real_publish = __import__("karaoke.pipeline", fromlist=["_publish_artifacts"])._publish_artifacts

            def spy_publish(artifacts, work, progress):
                events.append(("publish", artifacts[0].stem.split()[0]))
                return real_publish(artifacts, work, progress)

            with patch("karaoke.pipeline._prepare_song", side_effect=fake_prepare), \
                    patch("karaoke.pipeline._build_outputs", side_effect=fake_build), \
                    patch("karaoke.pipeline._publish_artifacts", side_effect=spy_publish):
                convert_batch(items, lambda *_: None, lambda *_: None, device="cpu", staging_dir=staging)

            self.assertEqual(events, [
                ("prepare", "a"), ("build", "a"), ("publish", "a"),
                ("prepare", "b"), ("build", "b"), ("publish", "b"),
            ])
            self.assertEqual(list(staging.glob(".karaoke-*")), [])
            self.assertEqual(parser().parse_args(["batch", "q.json", "--staging-dir", "s"]).staging_dir, Path("s"))

    def test_poster_suffix_cli_parsing_accepts_leading_hyphen(self):
        from karaoke.__main__ import _normalize_argv

        for argv, expected in (
            (["convert", "a.mp3", "--poster-suffix", "-poster"], "-poster"),
            (["convert", "a.mp3", "--poster-suffix=-poster"], "-poster"),
            (["convert", "a.mp3", "--poster-suffix", ""], ""),
            (["render", "p.karaoke", "--poster-suffix", "-thumb"], "-thumb"),
            (["batch", "q.json", "--poster-suffix", "-poster"], "-poster"),
            (["batch", "q.json"], None),
        ):
            parsed = parser().parse_args(_normalize_argv(argv))
            self.assertEqual(parsed.poster_suffix, expected)

    def test_convert_and_batch_publish_mp4_poster_sidecar_and_ignore_kyo(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            staging = root / "staging"
            kyo_dir = root / "kyo"
            mp4_dir = root / "videos"
            src = root / "song.mp3"
            src.write_bytes(b"audio")

            def fake_pack(project, inst, imgs, dest, work, progress, **kwargs):
                self.assertEqual(kwargs["original"].read_bytes(), b"audio")
                dest.write_bytes(b"kyo-bytes")

            def fake_render(project, inst, imgs, dest, work, progress, *, original=None, vocal_tracks=()):
                self.assertEqual(vocal_tracks, (0.0,) if original else ())
                dest.write_bytes(b"mp4-bytes")

            def fake_poster(video, dest):
                self.assertTrue(video.is_file())
                dest.write_bytes(b"jpg-bytes")
                return dest

            items = [BatchItem(
                source=src, output=kyo_dir, lyrics=None, images=[],
                language="auto", model="turbo", output_format="kyo",
                include_vocals=True, extra_outputs=(("mp4", mp4_dir),),
                poster_suffix="-poster",
            )]

            def fake_prepare(source, work, *args, **kwargs):
                (work / "project").mkdir(exist_ok=True)
                prep = self._prepared(source, work)
                original = source if kwargs["include_vocals"] else None
                return _PreparedSong(prep.project, prep.instrumental, prep.images, prep.stem, original)

            with patch("karaoke.pipeline._prepare_song", side_effect=fake_prepare), \
                    patch("karaoke.pipeline.pack", side_effect=fake_pack), \
                    patch("karaoke.pipeline.render", side_effect=fake_render), \
                    patch("karaoke.pipeline.extract_poster", side_effect=fake_poster):
                # First run via staging_dir + extra_outputs (kyo + mp4 with poster).
                res1 = convert_batch(items, lambda *_: None, lambda *_: None, device="cpu", staging_dir=staging)
                # Second run onto the same mp4_dir verifies versioned stem parity.
                res2 = convert_batch(
                    [BatchItem(source=src, output=mp4_dir, lyrics=None, images=[],
                               language="auto", model="turbo", output_format="mp4",
                               poster_suffix="-poster")],
                    lambda *_: None, lambda *_: None, device="cpu",
                )

            self.assertEqual(res1[0][1], "")
            self.assertEqual(res2[0][1], "")
            self.assertEqual(sorted(p.name for p in kyo_dir.iterdir()), ["song (караоке).kyo"])
            self.assertEqual(
                {p.name for p in mp4_dir.iterdir()},
                {
                    "song (караоке).mp4",
                    "song (караоке)-poster.jpg",
                    "song (караоке) (2).karaoke",
                    "song (караоке) (2).mp4",
                    "song (караоке) (2)-poster.jpg",
                },
            )
            self.assertEqual((mp4_dir / "song (караоке)-poster.jpg").read_bytes(), b"jpg-bytes")
            self.assertEqual(list(staging.glob(".karaoke-*")), [])

    def test_invalid_poster_suffix_is_rejected_before_processing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src = root / "song.mp3"
            src.write_bytes(b"audio")
            for bad in ("../invalid", "sub/poster", r"sub\poster", "a:b", "-\tposter"):
                with self.assertRaises(ValueError):
                    convert_batch(
                        [BatchItem(source=src, output=root, lyrics=None, images=[],
                                   language="auto", model="turbo", output_format="mp4",
                                   poster_suffix=bad)],
                        lambda *_: None, lambda *_: None, device="cpu",
                    )

    def test_metadata_field_parsing_resolution_and_filename_fallback(self):
        from karaoke.audio import (
            DEFAULT_METADATA_FIELDS, parse_metadata_fields, read_tags, resolve_mp4_metadata,
        )

        self.assertEqual(parse_metadata_fields(None), DEFAULT_METADATA_FIELDS)
        self.assertEqual(parse_metadata_fields("none"), ())
        self.assertEqual(parse_metadata_fields(""), ())
        self.assertEqual(parse_metadata_fields("title, artist, year, genre, title"),
                         ("title", "artist", "year", "genre"))
        with self.assertRaises(ValueError):
            parse_metadata_fields("title,not_a_real_tag")

        with tempfile.TemporaryDirectory() as folder:
            untagged = Path(folder) / "Poets Of The Fall - Carnival of Rust.wav"
            untagged.write_bytes(b"not-a-valid-wav")
            fallback_tags = read_tags(untagged)
            self.assertEqual(fallback_tags["artist"], "Poets Of The Fall")
            self.assertEqual(fallback_tags["title"], "Carnival of Rust")

        source_tags = {
            "title": "Carnival of Rust",
            "artist": "Poets Of The Fall",
            "album": "Alchemy, Vol. 1",
            "date": "2011-03-15 21:00:00",
            "genre": "rock",
        }
        self.assertEqual(
            resolve_mp4_metadata(source_tags, DEFAULT_METADATA_FIELDS),
            {
                "title": "Carnival of Rust",
                "artist": "Poets Of The Fall",
                "date": "2011",
                "album": "Alchemy, Vol. 1",
            },
        )
        self.assertEqual(
            resolve_mp4_metadata(
                source_tags, ("title", "artist", "year", "album", "genre"),
                overrides={"album": "Best Of", "year": "2012-01-01"},
            ),
            {
                "title": "Carnival of Rust",
                "artist": "Poets Of The Fall",
                "date": "2012",
                "album": "Best Of",
                "genre": "rock",
            },
        )
        self.assertEqual(
            resolve_mp4_metadata(source_tags, ("date",)),
            {"date": "2011-03-15 21:00:00"},
        )
        self.assertEqual(resolve_mp4_metadata(source_tags, ()), {})

    def test_metadata_project_roundtrip_cli_and_batch_validation(self):
        from karaoke.__main__ import _normalize_argv, _parse_metadata_overrides

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project_path = root / "project.json"
            proj = Project(
                "Song", "Artist", 1000, [Word("Hi", 100, 500)],
                metadata={"title": "Song", "artist": "Artist", "date": "2024", "album": "LP"},
            )
            proj.save(project_path)
            loaded = Project.load(project_path)
            self.assertEqual(loaded.metadata, proj.metadata)

            parsed = parser().parse_args(_normalize_argv([
                "convert", "a.mp3",
                "--metadata-fields", "title,artist,year,genre",
                "--metadata", "album=My Album",
                "--metadata", "year=2025",
            ]))
            self.assertEqual(parsed.metadata_fields, "title,artist,year,genre")
            self.assertEqual(
                _parse_metadata_overrides(parsed.metadata),
                {"album": "My Album", "year": "2025"},
            )
            with self.assertRaises(ValueError):
                _parse_metadata_overrides(["invalid_no_equals"])

            src = root / "song.mp3"
            src.write_bytes(b"audio")
            with self.assertRaises(ValueError):
                convert_batch(
                    [BatchItem(source=src, output=root, lyrics=None, images=[],
                               language="auto", model="turbo", output_format="mp4",
                               metadata_fields=("title", "bogus"))],
                    lambda *_: None, lambda *_: None, device="cpu",
                )

    def test_rerender_and_kyo_export_keep_selected_metadata_fields(self):
        from karaoke.instrumental import export_video

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "Project.karaoke"
            source.mkdir()
            save_wav(source / "instrumental.wav", np.zeros((2, 44100)))
            for fields, expected in (([], {}), (["artist", "genre"], {"artist": "Группа", "genre": "Pop"})):
                with self.subTest(fields=fields):
                    project = Project("Песня", "Группа", 1000, [Word("Раз", 10, 500)],
                                      metadata={"genre": "Pop"}, metadata_fields=fields)
                    project.save(source / "project.json")
                    song = rerender(source, root, None, lambda *_: None, output_format="kyo")
                    with patch("karaoke.instrumental.render") as render:
                        render.side_effect = lambda *args, **kwargs: args[3].touch()
                        export_video(song, song.with_suffix(".mp4"))
                        self.assertEqual(render.call_args.args[0].metadata, expected)
                    with patch("karaoke.pipeline.render") as render:
                        render.side_effect = lambda *args, **kwargs: args[3].touch()
                        rerender(source, root, None, lambda *_: None)
                        self.assertEqual(render.call_args.args[0].metadata, expected)
                        rerender(source, root, None, lambda *_: None, metadata_fields="title")
                        self.assertEqual(render.call_args.args[0].metadata, {"title": "Песня"})
                    self.assertEqual(Project.load(source / "project.json"), project)

    def test_extract_cover_and_blurred_pillarbox_background_mode(self):
        import subprocess
        from imageio_ffmpeg import get_ffmpeg_exe
        from PIL import Image
        from karaoke.audio import extract_cover
        from karaoke.render import _photo

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            art = root / "art.jpg"
            # Distinct red square artwork so centered square vs blurred margins are verifiable.
            Image.new("RGB", (200, 200), (220, 40, 40)).save(art, format="JPEG")
            with_cover = root / "Artist - Track.m4a"
            no_cover = root / "Artist - Plain.m4a"
            ffmpeg = get_ffmpeg_exe()
            subprocess.run(
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                    "-i", str(art), "-map", "0:a:0", "-map", "1:v:0",
                    "-c:a", "aac", "-c:v", "mjpeg", "-disposition:v:0", "attached_pic",
                    "-t", "1", str(with_cover),
                ],
                check=True,
            )
            subprocess.run(
                [
                    ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                    "-c:a", "aac", "-t", "1", str(no_cover),
                ],
                check=True,
            )

            extracted = extract_cover(with_cover, root / "cover.png")
            self.assertEqual(extracted, root / "cover.png")
            with Image.open(extracted) as img:
                self.assertEqual(img.size, (200, 200))
            composed = _photo(extracted)
            self.assertEqual(composed.size, (1920, 1080))
            # Center is brighter than the dimmed blurred side margin.
            self.assertGreater(composed.getpixel((960, 540))[0], composed.getpixel((80, 540))[0])

            missing = extract_cover(no_cover, root / "missing.png")
            self.assertIsNone(missing)
            self.assertFalse((root / "missing.png").exists())

    def test_background_mode_cli_validation_and_relative_project_cover(self):
        from PIL import Image
        from karaoke.__main__ import _normalize_argv
        from karaoke.pipeline import rerender

        self.assertEqual(
            parser().parse_args(_normalize_argv(["convert", "a.mp3", "--background-mode", "cover"])).background_mode,
            "cover",
        )
        self.assertEqual(
            parser().parse_args(_normalize_argv(["batch", "q.json", "--background-mode", "cover"])).background_mode,
            "cover",
        )
        self.assertEqual(
            parser().parse_args(_normalize_argv(["batch", "q.json", "--background-mode", "cover",
                                                 "--image", "fallback.jpg"])).image,
            [Path("fallback.jpg")],
        )
        self.assertEqual(parser().parse_args(["convert", "a.mp3"]).background_mode, "default")
        self.assertIsNone(parser().parse_args(["batch", "q.json"]).background_mode)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src = root / "song.mp3"
            src.write_bytes(b"audio")
            fallback_img = root / "fallback.png"
            Image.new("RGB", (64, 64), "green").save(fallback_img)
            with self.assertRaises(ValueError):
                convert_batch(
                    [BatchItem(source=src, output=root, lyrics=None, images=[],
                               language="auto", model="turbo", background_mode="invalid")],
                    lambda *_: None, lambda *_: None, device="cpu",
                )

            # Verify cover-mode priority: embedded cover -> fallback image -> built-in aurora.
            from karaoke.pipeline import _prepare_song
            import numpy as np

            def run_prepare(extracted_cover):
                work = root / f"work_{'hit' if extracted_cover else 'miss'}"
                work.mkdir()
                def fake_extract(_src, dest):
                    if not extracted_cover:
                        return None
                    Image.new("RGB", (64, 64), "red").save(dest)
                    return dest
                dummy_mix = np.zeros((2, 44100), dtype=np.float32)
                with patch("karaoke.pipeline.read_tags", return_value={"title": "T", "artist": "A"}), \
                        patch("karaoke.pipeline.decode", return_value=dummy_mix), \
                        patch("karaoke.pipeline.extract_cover", side_effect=fake_extract), \
                        patch("karaoke.pipeline.models.ensure"), \
                        patch("karaoke.pipeline.separate", return_value=(dummy_mix, dummy_mix)), \
                        patch("karaoke.pipeline.mono16", return_value=np.ones(16000, dtype=np.float32)), \
                        patch("karaoke.pipeline.align", return_value=[Word("Hi", 100, 500)]):
                    lyr = root / "song.txt"
                    lyr.write_text("Hi\n", encoding="utf-8")
                    return _prepare_song(
                        src, work, lyr, [fallback_img], "en", "turbo", "cpu",
                        lambda *_: None, background_mode="cover",
                    )

            with_art = run_prepare(True)
            self.assertEqual(with_art.project.images, ["cover.png"])
            self.assertEqual(with_art.images[0].name, "cover.png")

            without_art = run_prepare(False)
            self.assertEqual(without_art.images, [fallback_img.resolve()])
            self.assertEqual(without_art.project.images, [str(fallback_img.resolve())])

            # Verify rerender resolves a relative cover.png stored inside the .karaoke folder.
            proj_dir = root / "Track.karaoke"
            proj_dir.mkdir()
            Image.new("RGB", (64, 64), "blue").save(proj_dir / "cover.png")
            (proj_dir / "instrumental.wav").write_bytes(b"wav")
            Project("Track", "Artist", 1000, [Word("Hi", 100, 500)], ["cover.png"]).save(proj_dir / "project.json")
            seen_images = []

            def fake_export(project, inst, imgs, work, output, stem, fmt, progress, **kwargs):
                seen_images.extend(imgs)
                out = output / f"{stem}.{fmt}"
                out.touch()
                return out

            with patch("karaoke.pipeline._export", side_effect=fake_export):
                rerender(proj_dir, root, None, lambda *_: None)
            self.assertEqual(seen_images, [(proj_dir / "cover.png").resolve()])

    def test_include_vocals_levels_parsing_cli_and_batch_forwarding(self):
        from karaoke.__main__ import _normalize_argv, _resolve_vocal_option
        from karaoke.audio import parse_vocal_tracks
        from karaoke.pipeline import rerender

        self.assertEqual(parse_vocal_tracks(None), ())
        self.assertEqual(parse_vocal_tracks(False), ())
        self.assertEqual(parse_vocal_tracks(True), (0.0,))
        self.assertEqual(parse_vocal_tracks("none"), ())
        self.assertEqual(parse_vocal_tracks("-7.5;0"), (-7.5, 0.0))
        self.assertEqual(parse_vocal_tracks("0,-7.5;-0"), (0.0, -7.5))
        self.assertEqual(parse_vocal_tracks([-7.5, 0, -7.5]), (-7.5, 0.0))
        for bad in ("+3", "-35", "abc", [True], [float("nan")]):
            with self.assertRaises(ValueError):
                parse_vocal_tracks(bad)

        for argv, expected in (
            (["convert", "a.mp3", "--include-vocals"], True),
            (["convert", "a.mp3", "--include-vocals=-7.5;0"], "-7.5;0"),
            (["convert", "a.mp3", "--include-vocals", "-7.5;0"], "-7.5;0"),
            (["convert", "a.mp3", "--include-vocals", "0;-7.5"], "0;-7.5"),
            (["render", "p.karaoke", "--original", "a.mp3", "--include-vocals", "-7.5;0"], "-7.5;0"),
            (["batch", "q.json", "--include-vocals=-7.5;0"], "-7.5;0"),
            (["convert", "a.mp3"], None),
        ):
            parsed = parser().parse_args(_normalize_argv(argv))
            self.assertEqual(parsed.include_vocals, expected)

        self.assertEqual(_resolve_vocal_option(True, "kyo"), (True, ()))
        self.assertEqual(_resolve_vocal_option(True, "mp4"), (True, (0.0,)))
        self.assertEqual(_resolve_vocal_option("-7.5;0", "kyo"), (True, (-7.5, 0.0)))
        self.assertEqual(_resolve_vocal_option("none", "mp4"), (False, ()))

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src = root / "song.mp3"
            src.write_bytes(b"audio")
            kyo_dir = root / "kyo"
            mp4_dir = root / "mp4"
            seen_render = []

            def fake_prepare(source, work, *args, **kwargs):
                (work / "project").mkdir(exist_ok=True)
                self.assertTrue(kwargs.get("include_vocals"))
                prep = self._prepared(source, work)
                return _PreparedSong(prep.project, prep.instrumental, prep.images, prep.stem, source)

            def fake_pack(project, inst, imgs, dest, work, progress, **kwargs):
                self.assertEqual(kwargs.get("original"), src)
                dest.write_bytes(b"kyo")

            def fake_render(project, inst, imgs, dest, work, progress, **kwargs):
                seen_render.append((kwargs.get("original"), kwargs.get("vocal_tracks")))
                dest.write_bytes(b"mp4")

            with patch("karaoke.pipeline._prepare_song", side_effect=fake_prepare), \
                    patch("karaoke.pipeline.pack", side_effect=fake_pack), \
                    patch("karaoke.pipeline.render", side_effect=fake_render):
                res = convert_batch(
                    [BatchItem(source=src, output=kyo_dir, lyrics=None, images=[],
                               language="auto", model="turbo", output_format="kyo",
                               extra_outputs=(("mp4", mp4_dir),),
                               vocal_tracks=(-7.5, 0.0))],
                    lambda *_: None, lambda *_: None, device="cpu",
                )
            self.assertEqual(res[0][1], "")
            self.assertEqual(seen_render, [(src, (-7.5, 0.0))])

            for fmt in ("mp4", "kyo"):
                with self.subTest(fmt=fmt), self.assertRaisesRegex(ValueError, "--original"):
                    rerender(root, root, None, lambda *_: None, output_format=fmt,
                             original=None, vocal_tracks=(-7.5,))
