import subprocess
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
from PIL import Image
from imageio_ffmpeg import get_ffmpeg_exe

from karaoke import render as render_module
from karaoke.render import _photo, _segment_bounds, render
from karaoke.subtitles import LYRIC_PANEL, lyric_lines, make_ass
from karaoke.timeline import Project, Word


class SubtitlesTest(unittest.TestCase):
    def test_silence_only_fills_missing_part_of_title_and_countdown(self):
        for offset in (0, 689, 4000, 7300, 8999, 9000, 9500, 9999, 10_000, 10_001, 12_340):
            with self.subTest(offset=offset):
                project = Project("Заголовок", "Группа", 20_000, [Word("Текст", offset, offset + 800)],
                                  label_language="en")
                self.assertEqual(project.pad_ms, max(0, 9000 - offset))
                subtitles = make_ass(project)
                count = max(500, (offset + 5) // 10 - 400) / 100
                # The two sides of the threshold can round to the same ASS time.
                has_timer = offset >= 10_000
                title_end = 5 if has_timer else count
                for label in ("Заголовок", "ГРУППА"):
                    cue, = (line for line in subtitles.splitlines() if line.endswith(label))
                    self.assertIn(f",0:00:00.00,0:00:{title_end:05.2f},", cue)
                self.assertEqual(subtitles.count(r"\t(\clip"), int(has_timer))
                self.assertEqual(subtitles.count("}Intro"), int(has_timer))
                self.assertEqual("}00:05" in subtitles, has_timer)
                countdown = [line for line in subtitles.splitlines() if r"\fs108" in line]
                self.assertEqual([x[-1] for x in countdown], list("4321"))
                for i, line in enumerate(countdown):
                    start = i + count
                    self.assertIn(f",0:00:{start:05.2f},0:00:{start + 1:05.2f},", line)

    def test_localized_labels_are_visible_only_with_their_progress_bar(self):
        words = [Word("First", 25_000, 26_000), Word("Second", 46_000, 47_000)]
        for language, intro, instrumental in (("ru", "Вступление", "Проигрыш"),
                                              ("en", "Intro", "Instrumental break")):
            with self.subTest(language=language):
                song = Project("Song", "Artist", 50_000, words, label_language=language)
                cues = [line.split(",", 9) for line in make_ass(song).splitlines()
                        if line.startswith("Dialogue:")]
                bars = [cue[1:3] for cue in cues if r"\t(\clip" in cue[-1]]
                self.assertEqual(len(bars), 2)
                for label, interval in zip((intro, instrumental), bars):
                    cue, = (cue for cue in cues if cue[-1].endswith("}" + label))
                    self.assertEqual(cue[1:3], interval)

    def test_long_intro_clock_runs_to_first_word_then_hands_off_to_preview(self):
        song = Project("Title", "Artist", 85_000, [
            Word("First", 56_240, 57_000), Word("Second", 78_000, 79_000),
        ])
        self.assertEqual(song.pad_ms, 0)
        cues = [line.split(",", 9) for line in make_ass(song).splitlines()
                if line.startswith("Dialogue:")]
        bars = [cue[1:3] for cue in cues if r"\t(\clip" in cue[-1]]
        self.assertEqual(bars, [["0:00:05.00", "0:00:52.24"], ["0:00:57.00", "0:01:14.00"]])
        timers = [cue for cue in cues if "}00:" in cue[-1] and cue[1] < bars[0][1]]
        self.assertEqual(timers[0][1:3], ["0:00:05.00", "0:00:05.24"])
        self.assertEqual(timers[-1][1:3], ["0:00:51.24", "0:00:52.24"])
        self.assertEqual([cue[-1][-5:] for cue in timers], [f"00:{n:02}" for n in range(52, 4, -1)])
        self.assertTrue(all(left[2] == right[1] for left, right in zip(timers, timers[1:])))
        preview, sung = [cue for cue in cues if cue[-1].endswith("First")]
        self.assertEqual(preview[1:3], ["0:00:52.24", "0:00:56.24"])
        self.assertEqual(sung[1], "0:00:56.24")
        self.assertEqual([cue[-1][-1] for cue in cues if r"\fs108" in cue[-1]], list("43214321"))

    def test_pause_between_words_is_not_sung(self):
        project = Project("Название", "", 15_000, [
            Word("Раз", 320, 657), Word("два", 858, 1128),
        ])
        ass = make_ass(project)
        cue, = (line for line in ass.splitlines() if r"\kf" in line)
        self.assertIn(",0:00:09.00,", cue)
        self.assertIn(r"{\kf34}Раз{\k20} {\kf27}два", cue)

    def test_line_breaks_and_long_words(self):
        words = [
            Word("Раз", 5, 210, line_end=True),
            Word("два", 214, 398),
            Word("три", 1800, 2056),
            Word("длинное" * 10, 2056, 3197),
        ]
        self.assertEqual(lyric_lines(words), [[word] for word in words])

    def test_sustained_last_note_keeps_phrase_together(self):
        phrase = [Word("И", 0, 250), Word("только", 250, 800),
                  Word("ты", 800, 9000, line_end=True)]
        self.assertEqual(lyric_lines(phrase), [phrase])

    def test_input_cannot_insert_ass_commands(self):
        project = Project("{\\fs1}\nПесня", "", 10_000, [Word(r"Слово\N", 7000, 9000)])
        ass = make_ass(project)
        self.assertNotIn(r"{\fs1}", ass)
        self.assertNotIn(r"Слово\N", ass)

    def test_precomposite_option_omits_only_lyric_panel_from_ass(self):
        project = Project("Песня", "Группа", 20_000, [Word("Слово", 10_500, 11_500)])
        full = make_ass(project)
        without_lp = make_ass(project, include_lyric_panel=False)
        self.assertIn(LYRIC_PANEL.drawing(), full)
        self.assertNotIn(LYRIC_PANEL.drawing(), without_lp)
        self.assertIn("Слово", without_lp)
        self.assertIn("ГРУППА", without_lp)


class RenderTest(unittest.TestCase):
    def test_complete_portrait_and_panorama_with_coloured_margins(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "photo.png"
            image = Image.new("RGB", (240, 480), "green")
            image.paste("red", (0, 0, 240, 12))
            image.paste("blue", (0, 468, 240, 480))
            image.save(path)
            portrait = _photo(path)
            self.assertEqual(portrait.size, (1920, 1080))
            self.assertGreater(portrait.getpixel((960, 8))[0], 200)
            self.assertGreater(portrait.getpixel((960, 1070))[2], 200)
            self.assertTrue(30 < portrait.getpixel((200, 540))[1] < portrait.getpixel((720, 540))[1])

            image.transpose(Image.Transpose.ROTATE_90).save(path)
            wide = _photo(path)
            self.assertGreater(wide.getpixel((8, 540))[0], 130)
            self.assertGreater(wide.getpixel((1912, 540))[2], 130)
            self.assertTrue(40 < wide.getpixel((960, 40))[1] < wide.getpixel((960, 80))[1])

    def test_mp4_from_kyo_uses_embedded_jpeg_once_and_adds_black_panels(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image, backing, output = root / "slide0.jpg", root / "instrumental.opus", root / "song.mp4"
            Image.new("RGB", (1920, 1080), "white").save(image)
            subprocess.run([get_ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "anullsrc=d=15",
                            "-c:a", "libopus", str(backing)], check=True)
            project = Project("Song", "Artist", 15_000, [Word("A", 10_500, 11_000)])
            render(project, backing, [image], output, root, lambda _: None, prepared_images=True)
            data = subprocess.check_output([
                get_ffmpeg_exe(), "-v", "error", "-i", str(output), "-vf", "fps=1,scale=960:540",
                "-pix_fmt", "gray", "-f", "rawvideo", "-",
            ])
            frames = np.frombuffer(data, dtype=np.uint8).reshape((15, 540, 960))
            # Title, timer, countdown circle, lyrics and plain background during the outro.
            for frame, x, y in [(1, 330, 260), (5, 240, 260), (8, 460, 60), (11, 75, 260)]:
                self.assertGreater(frames[frame, y, 0], 245)
                self.assertAlmostEqual(int(frames[frame, y, x]), 127, delta=6)
                self.assertGreater(frames[-1, y, x], 245)

    def test_libass_fills_the_intro_bar(self):
        project = Project("Song", "Artist", 32_000, [Word("A", 25_000, 26_000)], label_language="ru")
        self.check_bar(project, start=5)

    def test_libass_fills_the_interlude_bar(self):
        project = Project("Song", "", 32_000, [Word("A", 0, 1000), Word("B", 21_000, 22_000)],
                          label_language="en")
        self.check_bar(project, start=10)

    def check_bar(self, project, start):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "lyrics.ass").write_text(make_ass(project), encoding="utf-8")
            # Sample every four seconds until the progress bar gives way to the lyrics.
            raw = subprocess.check_output([
                get_ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", "color=s=1920x1080:r=1",
                "-vf", f"setpts=(4*N+{start})/TB,ass=lyrics.ass,crop=1920:340:0:300",
                "-frames:v", "5", "-fps_mode", "passthrough", "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
            ], cwd=directory)
            frames = np.frombuffer(raw, dtype=np.uint8).reshape((5, 340, 1920, 3))
            r, g, b = frames.transpose(3, 0, 1, 2)
            mint = (r < 155) & (g > 200) & (b > 170)
            # The label above the digits disappears as the 4–3–2–1 starts.
            np.testing.assert_array_equal(mint[:, :100].any(axis=(1, 2)), [True] * 4 + [False])
            widths = mint[:, 320].sum(axis=1)
            np.testing.assert_allclose(widths, [0, 220, 440, 660, 0], atol=6)

    def test_cancel_during_encoding_releases_the_files(self):
        class Cancelled(Exception):
            pass

        def cancel(value):
            if value > 0.06:
                raise Cancelled

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wav = root / "instrumental.wav"
            with wave.open(str(wav), "wb") as target:
                target.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
                target.writeframes(bytes(44100 * 4))
            project = Project("Тест", "", 1000, [Word("Старт", 0, 900)])
            with self.assertRaises(Cancelled):
                render(project, wav, [], root / "out.mp4", root, cancel)

    def test_mp4_with_padded_audio_and_two_backgrounds(self):
        with tempfile.TemporaryDirectory(prefix="видео [тест] ") as directory:
            root = Path(directory)
            images = [root / "Красный фон.png", root / "Синий фон.jpg"]
            Image.new("RGB", (33, 99), "red").save(images[0])
            Image.new("RGB", (72, 39), "blue").save(images[1])
            wav = root / "минус.wav"
            with wave.open(str(wav), "wb") as target:
                target.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
                noise = np.random.default_rng(42).integers(-8000, 8000, 44100 * 5, dtype="<i2")
                target.writeframes(noise.tobytes())
            output = root / "готово.mp4"
            project = Project("Тест", "", 2500, [Word("Старт", 500, 1980)])
            progress = []
            render(project, wav, images, output, root, progress.append)
            self.assertEqual(progress, sorted(progress))
            self.assertEqual(progress[-1], 1)

            decoder = [get_ffmpeg_exe(), "-v", "error", "-i", str(output)]
            sound = subprocess.check_output(decoder + ["-ac", "1", "-f", "f32le", "-"])
            samples = np.frombuffer(sound, dtype="<f4")
            self.assertAlmostEqual(len(samples) / 44100, 11, delta=0.03)
            self.assertLess(samples[:int(8.45 * 44100)].std(), 0.001)
            self.assertGreater(samples[int(8.55 * 44100):].std(), 0.02)

            video = subprocess.check_output(decoder + [
                "-vf", "fps=10,scale=320:180", "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
            ])
            frames = np.frombuffer(video, dtype=np.uint8).reshape((-1, 180, 320, 3))
            self.assertEqual(len(frames), 110)
            red, blend, blue = frames[[8, 50, 95], 10, 10, :]
            self.assertGreater(red[0], 100)
            self.assertGreater(blue[2], 100)
            self.assertTrue(blend[0] > 45 and blend[2] > 45)

            # Inspect the bottom edge at native resolution and frame rate. The bar
            # advances left to right throughout the video, including the 8.5 s of silence.
            bottom = subprocess.check_output(decoder + [
                "-vf", "crop=1920:10:0:1070", "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
            ])
            strip = np.frombuffer(bottom, dtype=np.uint8).reshape((-1, 10, 1920, 3))
            self.assertEqual(len(strip), 330)
            # A dark two-pixel border separates the track from either background.
            dark = np.all(strip < 80, axis=3)
            self.assertTrue(dark[:, [0, 1, -2, -1]].all())
            self.assertTrue(dark[:, :, [0, 1, -2, -1]].all())
            track = strip[:, 2:-2, 2:-2]
            np.testing.assert_allclose(track[0].mean(axis=(0, 1)), [72, 85, 107], atol=10)
            r, g, b = track.transpose(3, 0, 1, 2)
            filled = (r < 145) & (g > 145) & (b > 125)
            self.assertFalse(filled[0].any())
            np.testing.assert_allclose(filled[-1].sum(axis=1), [1916] * 6, atol=4)
            # Allow for colour bleed at the moving edge after H.264 compression.
            expected = np.arange(1916) < np.linspace(0, 1916, len(track))[:, None]
            errors = np.count_nonzero(filled[:, 3] != expected, axis=1)
            self.assertLessEqual(errors.max(), 4, f"Progress bar at frame {errors.argmax()}")

            # The first word is white until t=9.0, then fills with amber.
            def active_pixels(frame):
                r, g, b = frames[frame, 40:64, 95:225].transpose(2, 0, 1)
                return np.count_nonzero((r > 200) & (g > 115) & (g < 205) & (b < 100))

            white = np.all(frames[88, 40:64, 95:225] > 210, axis=2)
            self.assertGreater(np.count_nonzero(white), 30)
            self.assertEqual(active_pixels(88), 0)
            self.assertGreater(active_pixels(95), 0)
            self.assertGreater(active_pixels(104), active_pixels(95))

    def test_segment_bounds_partition_frames_without_gaps_or_overlap(self):
        for total, workers in ((1, 1), (330, 2), (450, 3), (4081, 12)):
            bounds = _segment_bounds(total, workers)
            self.assertEqual(bounds[0][0], 0)
            self.assertEqual(bounds[-1][1], total)
            self.assertTrue(all(left[1] == right[0] for left, right in zip(bounds, bounds[1:])))
            self.assertTrue(all(stop > start for start, stop in bounds))

    @staticmethod
    def _finished_process(code=0):
        proc = MagicMock()
        proc.stdout = ()
        proc.poll.return_value = proc.wait.return_value = code
        return proc

    def test_cancel_while_parallel_ffmpeg_is_silent_or_muxing(self):
        for stalled in ("seg00.mp4", "out.mp4"):
            with self.subTest(stalled=stalled), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                waiting = threading.Event()
                killed = threading.Event()

                def wait(timeout=None):
                    waiting.set()
                    if killed.wait(2 if timeout is None else timeout):
                        return -1
                    if timeout is None:
                        self.fail("FFmpeg was not stopped")
                    raise subprocess.TimeoutExpired(stalled, timeout)

                def spawn(args, **kwargs):
                    proc = self._finished_process()
                    if Path(args[-1]).name == stalled:
                        proc.wait.side_effect = wait
                        proc.poll.side_effect = lambda: -1 if killed.is_set() else None
                        proc.kill.side_effect = killed.set
                    return proc

                previous = None

                def stop(value):
                    nonlocal previous
                    if waiting.is_set() and previous == value:
                        raise InterruptedError()
                    previous = value

                with patch.object(subprocess, "Popen", side_effect=spawn), self.assertRaises(InterruptedError):
                    render_module._render_parallel(
                        "ffmpeg", "fps=30", root / "input.wav", 0, 10, 300, 2,
                        "libx264", render_module._X264_ARGS, root / "out.mp4", root, stop, 0,
                    )
                self.assertTrue(killed.is_set())

    def test_no_encoder_retry_for_audio_mux_disk_or_callback_errors(self):
        for failure in ("audio.m4a", "out.mp4", "seg00.mp4", "callback"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                project = Project("Song", "", 1000, [Word("Start", 0, 900)])

                def spawn(args, **kwargs):
                    if Path(args[-1]).name == failure:
                        kwargs["stderr"].write(b"test failure")
                        return self._finished_process(1)
                    return self._finished_process()

                def report(value):
                    if failure == "callback" and value == 0.97:
                        raise RuntimeError("test failure")

                with patch.object(render_module, "_segment_count", return_value=2), \
                        patch.object(render_module, "_slideshow"), \
                        patch.object(render_module, "_select_video_encoder",
                                     return_value=("h264_amf", render_module._AMF_ARGS)), \
                        patch.object(subprocess, "Popen", side_effect=spawn) as calls:
                    with self.assertRaisesRegex(RuntimeError, "test failure"):
                        render(project, root / "input.wav", [], root / "out.mp4", root, report)
                self.assertFalse(any("libx264" in call.args[0] for call in calls.call_args_list))

    def test_fallback_to_libx264_when_hardware_encoder_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wav = root / "instrumental.wav"
            with wave.open(str(wav), "wb") as target:
                target.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
                target.writeframes(bytes(44100 * 4))
            output = root / "out.mp4"
            project = Project("Тест", "", 1000, [Word("Старт", 0, 900)])
            real_popen = subprocess.Popen

            def fail_amf(args, **kwargs):
                if "h264_amf" in args:
                    kwargs["stderr"].write(b"[h264_amf @ 0x1234] encoder initialization failed")
                    return self._finished_process(1)
                return real_popen(args, **kwargs)

            for cores in (1, 2):
                with self.subTest(cores=cores), patch.object(render_module.os, "cpu_count", return_value=cores), \
                        patch.object(render_module, "_select_video_encoder",
                                     return_value=("h264_amf", render_module._AMF_ARGS)), \
                        patch.object(subprocess, "Popen", side_effect=fail_amf) as calls:
                    render(project, wav, [], output, root, lambda _: None)
                    self.assertTrue(any("h264_amf" in call.args[0] for call in calls.call_args_list))
                    self.assertEqual(sum("libx264" in call.args[0] for call in calls.call_args_list), cores)
                    self.assertGreater(output.stat().st_size, 0)

    def test_extract_poster_writes_1080p_title_jpeg(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wav = root / "instrumental.wav"
            with wave.open(str(wav), "wb") as target:
                target.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
                target.writeframes(bytes(44100 * 4))
            output = root / "out.mp4"
            poster = root / "out-poster-%03d.jpg"
            project = Project("Song", "Artist", 1000, [Word("Start", 0, 900)])
            render(project, wav, [], output, root, lambda _: None)
            saved = render_module.extract_poster(output, poster)
            self.assertEqual(saved, poster)
            self.assertFalse((root / "out-poster-001.jpg").exists())
            self.assertTrue(poster.is_file() and poster.stat().st_size > 0)
            with Image.open(poster) as img:
                self.assertEqual(img.format, "JPEG")
                self.assertEqual(img.size, (1920, 1080))
                # The opening title, in white, is visible over the dark panel.
                title = np.asarray(img.convert("RGB"))[480:635, 650:1270]
                self.assertGreater(np.all(title > 190, axis=2).sum(), 500)

    def test_disabled_metadata_suppresses_automatic_tag_copying(self):
        self.assertEqual(render_module._metadata_args({}), ("-map_metadata", "-1"))

    def test_render_writes_mp4_container_metadata(self):
        from karaoke.audio import read_tags

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wav = root / "instrumental.wav"
            with wave.open(str(wav), "wb") as target:
                target.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
                target.writeframes(bytes(44100 * 4))
            project = Project(
                "Carnival of Rust", "Poets Of The Fall", 1000, [Word("Start", 0, 900)],
                metadata={
                    "title": "Carnival of Rust",
                    "artist": "Poets Of The Fall",
                    "album": "Alchemy, Vol. 1",
                    "date": "2011",
                    "genre": "rock",
                },
            )
            for workers in (1, 2):
                with self.subTest(workers=workers), patch.object(render_module, "_segment_count", return_value=workers):
                    output = root / f"out-{workers}.mp4"
                    render(project, wav, [], output, root, lambda _: None)
                    tags = read_tags(output)
                    self.assertEqual(tags.get("title"), "Carnival of Rust")
                    self.assertEqual(tags.get("artist"), "Poets Of The Fall")
                    self.assertEqual(tags.get("album"), "Alchemy, Vol. 1")
                    self.assertEqual(tags.get("date"), "2011")
                    self.assertEqual(tags.get("year"), "2011")
                    self.assertEqual(tags.get("genre"), "rock")
