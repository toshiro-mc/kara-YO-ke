import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
from PIL import Image
from imageio_ffmpeg import get_ffmpeg_exe

from karaoke import package, pipeline
from karaoke.__main__ import parser
from karaoke.audio import RATE, decode, read_tags, save_wav
from karaoke.instrumental import export_instrumental, export_video
from karaoke.timeline import Project, Word


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = self.root / "Тест.karaoke"
        self.source.mkdir()
        self.project = Project("Тест", "Группа", 1000, [Word("Раз", 150, 500, True)],
                               label_language="ru")
        self.project.save(self.source / "project.json")
        self.wav = self.source / "instrumental.wav"
        self.audio = np.zeros((2, RATE))
        self.audio[:, RATE // 4] = .7
        save_wav(self.wav, self.audio)

    def test_cli_build_and_unpack_standalone_song(self):
        photo = self.root / "private-filename.png"
        Image.new("RGB", (40, 100), "white").save(photo)
        proc = subprocess.run(
            [sys.executable, "-m", "karaoke", "render", str(self.source), "--format", "kyo",
             "--image", str(photo), "--label-language", "en", "--json-progress"],
            capture_output=True, encoding="utf-8", check=True, timeout=15,
        )
        events = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual(events[-2]["progress"], 100)
        result = Path(events[-1]["result"])
        self.assertEqual(result.name, "Тест.kyo")
        self.assertNotIn(photo.name.encode(), result.read_bytes())
        self.assertEqual(package.read_info(result), ("Тест", "Группа", 9850))
        self.assertEqual(Project.load(self.source / "project.json"), self.project)
        target = self.root / "player"
        target.mkdir()
        project, audio, slides = package.unpack(result, target, include_original=True)
        self.assertFalse((target / package.ORIGINAL).exists())
        self.assertEqual(project, package.read_project(result))
        self.assertEqual(project.label_language, "en")
        self.assertEqual(project.words, self.project.words)
        decoded = decode(audio)
        self.assertEqual(decoded.shape, self.audio.shape)
        self.assertAlmostEqual(np.argmax(abs(decoded[0])), RATE // 4, delta=2)
        self.assertEqual([p.name for p in slides], project.images)
        with Image.open(slides[0]) as image:
            self.assertEqual(image.size, (1920, 1080))
            self.assertLess(image.getpixel((960, 540))[0], 150)
        with self.assertRaises(FileExistsError):
            package.unpack(result, target)

    def test_optional_original_is_aligned_and_never_exported_as_the_backing(self):
        # A longer MP3, with unrelated tags and an impulse well after the backing's.
        original = self.root / "private-track.mp3"
        mix = np.zeros((RATE * 2, 2), dtype="<f4")
        mix[3 * RATE // 4] = .8
        subprocess.run([
            get_ffmpeg_exe(), "-nostdin", "-v", "error", "-f", "f32le", "-ar", str(RATE),
            "-ac", "2", "-i", "pipe:0", "-metadata", "title=private-title", str(original),
        ], input=mix.tobytes(), check=True)
        song = self.root / "Song.kyo"
        updates = []
        with tempfile.TemporaryDirectory() as work:
            package.pack(self.project, self.wav, [], song, Path(work), updates.append, original=original)
        self.assertEqual(updates, sorted(updates))
        self.assertEqual((updates[0], updates[-1]), (0, 1))
        self.assertEqual(package.read_project(song), self.project)
        self.assertNotIn(b"private-", song.read_bytes())

        export = self.root / "export"
        export.mkdir()
        _, backing, _ = package.unpack(song, export)
        self.assertEqual(list(export.iterdir()), [backing])
        copy = self.root / "backing.opus"
        export_instrumental(song, copy)
        self.assertEqual(copy.read_bytes(), backing.read_bytes())

        player = self.root / "player"
        player.mkdir()
        _, minus, _ = package.unpack(song, player, include_original=True)
        for track, sample in ((minus, 12000), (player / package.ORIGINAL, 36000)):
            pcm = subprocess.check_output([
                get_ffmpeg_exe(), "-nostdin", "-v", "error", "-i", str(track), "-f", "f32le", "-",
            ])
            decoded = np.frombuffer(pcm, dtype="<f4").reshape(-1, 2)
            self.assertEqual(decoded.shape, (48000, 2))
            self.assertAlmostEqual(np.argmax(abs(decoded[:, 0])), sample, delta=3)

    def test_original_member_and_manifest_must_agree(self):
        song = self.root / "broken.kyo"
        manifest = dict(version=1, title="Test", artist="", duration_ms=1000, label_language="en",
                        pad_ms=8850, images=[])
        for field, member in [({}, True), ({"original": "original.opus"}, False),
                              ({"original": "../outside.opus"}, True), ({"original": True}, True),
                              ({"original": None}, False)]:
            with ZipFile(song, "w") as archive:
                archive.writestr("manifest.json", json.dumps(manifest | field))
                archive.writestr("lyrics.json", "[]")
                archive.writestr(package.AUDIO, b"bad")
                if member:
                    archive.writestr(package.ORIGINAL, b"bad")
            with self.assertRaises(ValueError):
                package.read_info(song)

    def test_convert_publishes_only_a_package(self):
        self.enterContext(patch.object(pipeline, "_device", return_value="cpu"))
        self.enterContext(patch.object(pipeline.models, "ensure"))
        self.enterContext(patch.object(pipeline, "mono16", return_value=np.zeros(16000)))
        self.enterContext(patch.object(pipeline, "_run_stage",
                                       side_effect=[(self.audio, self.audio), self.project.words]))
        lyrics = self.root / "lyrics.txt"
        lyrics.write_text("Раз", encoding="utf-8")
        out = self.root / "library"
        result = pipeline.convert(self.wav, out, lyrics, [], "ru", "small", lambda *_: None,
                                  output_format="kyo", label_language="ru")
        self.assertEqual(list(out.iterdir()), [result])
        self.assertEqual(result.suffix, ".kyo")
        self.assertEqual(package.read_project(result).images, [])

    def test_cancel_and_name_collision(self):
        def cancel(value, _):
            if value:
                raise KeyboardInterrupt

        old = self.root / "Тест.kyo"
        old.write_bytes(b"old")
        with self.assertRaises(KeyboardInterrupt):
            pipeline.rerender(self.source, None, None, cancel, output_format="kyo")
        self.assertEqual(set(self.root.iterdir()), {old, self.source})
        new = pipeline.rerender(self.source, None, None, lambda *_: None, output_format="kyo")
        self.assertEqual(new.name, "Тест (2).kyo")
        self.assertEqual(package.read_project(new), self.project)
        self.assertEqual(old.read_bytes(), b"old")

    def test_cli_mp4_remains_default(self):
        for action in ("convert", "render"):
            self.assertEqual(parser().parse_args([action, "a"]).format, "mp4")
            self.assertEqual(parser().parse_args([action, "a", "--format", "kyo"]).format, "kyo")

    def test_export_original_and_mp3_without_title_silence(self):
        source = pipeline.rerender(self.source, None, None, lambda *_: None, output_format="kyo")
        with ZipFile(source) as package_file:
            opus = package_file.read(package.AUDIO)
        video = self.source.with_suffix(".mp4")
        video.touch()
        for path, ext, original in ((video, ".wav", self.wav.read_bytes()), (source, ".opus", opus)):
            with self.subTest(path=path):
                copy = self.root / ("минус" + ext)
                export_instrumental(path, copy)
                self.assertEqual(copy.read_bytes(), original)
                mp3 = self.root / f"{path.name}.mp3"
                export_instrumental(path, mp3)
                decoded = decode(mp3)
                self.assertEqual(decoded.shape, self.audio.shape)
                self.assertAlmostEqual(np.argmax(abs(decoded[0])), RATE // 4, delta=3)

    def test_export_protects_existing_files_on_failure(self):
        broken = self.root / "bad.kyo"
        broken.write_bytes(b"bad")
        old = self.root / "test.mp3"
        old.write_bytes(b"old")
        with self.assertRaises(FileExistsError):
            export_instrumental(broken, old)
        with self.assertRaises(ValueError):
            export_instrumental(broken, old, overwrite=True)
        self.assertEqual(old.read_bytes(), b"old")
        self.assertFalse(list(self.root.glob(".karaoke-*")))
        video = self.source.with_suffix(".mp4")
        with self.assertRaises(ValueError):
            export_instrumental(video, self.wav, overwrite=True)
        export_instrumental(video, old, overwrite=True)
        self.assertEqual(decode(old).shape, self.audio.shape)

    def test_invalid_packages(self):
        path = self.root / "bad.kyo"
        manifest = dict(version=1, title="Test", artist="", duration_ms=1000, label_language="en",
                        pad_ms=8850, images=[])
        for invalid in (dict(version=2), dict(artist=[]), dict(pad_ms=-1), dict(duration_ms=10**30),
                        dict(images=["../bad.jpg"]), dict(title="x" * 70000)):
            with ZipFile(path, "w") as archive:
                archive.writestr("manifest.json", json.dumps(manifest | invalid))
                archive.writestr("lyrics.json", "[]")
                archive.writestr("instrumental.opus", b"bad")
                if "images" in invalid:
                    archive.writestr("../bad.jpg", b"bad")
            with self.assertRaises(ValueError):
                package.read_info(path)

        for compression, text in [(ZIP_DEFLATED, "[]"), (0, "bad"), (0, '[{"text":123}]'),
                                  (0, '[{"text":"x","start_ms":150,"end_ms":1030}]')]:
            with ZipFile(path, "w", compression=compression) as archive:
                archive.writestr("manifest.json", json.dumps(manifest))
                archive.writestr("lyrics.json", text)
                archive.writestr("instrumental.opus", b"bad")
            if compression:
                with self.assertRaises(ValueError):
                    package.read_info(path)
            else:
                self.assertEqual(package.read_info(path), ("Test", "", 9850))
            with self.assertRaises(ValueError):
                package.read_project(path)

    def test_missing_original_or_mp4_copy_rejects_vocal_tracks_without_overwrite(self):
        song = self.root / "backing.kyo"
        with tempfile.TemporaryDirectory() as work:
            package.pack(self.project, self.wav, [], song, Path(work), lambda _: None)
        video = self.root / "video.mp4"
        video.write_bytes(b"source")
        destination = self.root / "existing.mp4"
        destination.write_bytes(b"keep")
        for source, reason in ((song, "KYO"), (video, "MP4")):
            with self.subTest(source=source), patch("karaoke.instrumental.render") as render:
                before = source.read_bytes()
                with self.assertRaisesRegex(ValueError, reason):
                    export_video(source, destination, overwrite=True, vocal_tracks=(-6, 0))
                render.assert_not_called()
                self.assertEqual(source.read_bytes(), before)
                self.assertEqual(destination.read_bytes(), b"keep")
                self.assertFalse(list(self.root.glob(".karaoke-*")))

    def test_export_kyo_with_vocal_tracks_preserves_audio_order_and_selected_tags(self):
        original = self.root / "original.wav"
        mix = np.zeros_like(self.audio)
        mix[:, 3 * RATE // 4] = .7
        save_wav(original, mix)
        self.project.metadata = {"album": "Альбом"}
        self.project.metadata_fields = ["artist", "album"]
        song = self.root / "song.kyo"
        with tempfile.TemporaryDirectory() as work:
            package.pack(self.project, self.wav, [], song, Path(work), lambda _: None, original=original)
        exported = self.root / "export.mp4"
        export_video(song, exported, vocal_tracks=(-12, 0))
        tags = read_tags(exported)
        self.assertEqual(tags["artist"], self.project.artist)
        self.assertEqual(tags["album"], "Альбом")
        self.assertEqual(tags["title"], exported.stem)  # No title tag, so read_tags uses the filename.

        # Backing and original have impulses at 250 ms and 750 ms respectively.
        for index, expected in enumerate((.25, .25, .75)):
            pcm = subprocess.check_output([
                get_ffmpeg_exe(), "-v", "error", "-i", str(exported), "-map", f"0:a:{index}",
                "-ac", "1", "-ar", "48000", "-f", "f32le", "-",
            ])
            samples = np.frombuffer(pcm, dtype="<f4")
            peak = np.argmax(abs(samples)) / 48000
            self.assertAlmostEqual(peak, self.project.pad_ms / 1000 + expected, delta=.01)
            if index == 1:
                # The quieter original impulse must still be present in the mix.
                at = (self.project.pad_ms + 750) * 48
                self.assertGreater(np.max(abs(samples[at - 480:at + 480])), .01)

    def test_manifest_metadata_roundtrip_and_validation(self):
        song = self.root / "Tagged.kyo"
        tagged = Project(
            "Тест", "Группа", 1000, [Word("Раз", 150, 500, True)],
            label_language="ru",
            metadata={"title": "Тест", "artist": "Группа", "album": "Альбом", "date": "2024"},
        )
        with tempfile.TemporaryDirectory() as work:
            package.pack(tagged, self.wav, [], song, Path(work), lambda _: None)
        loaded = package.read_project(song)
        self.assertEqual(loaded.title, "Тест")
        self.assertEqual(loaded.artist, "Группа")
        # Top-level title/artist are not duplicated inside manifest["metadata"].
        self.assertEqual(loaded.metadata, {"album": "Альбом", "date": "2024"})

        # Exporting MP4 from .kyo carries title, artist and manifest metadata into MP4 tags.
        exported = self.root / "Exported.mp4"
        export_video(song, exported)
        mp4_tags = read_tags(exported)
        self.assertEqual(mp4_tags.get("title"), "Тест")
        self.assertEqual(mp4_tags.get("artist"), "Группа")
        self.assertEqual(mp4_tags.get("album"), "Альбом")
        self.assertEqual(mp4_tags.get("date"), "2024")

        # Reject malformed manifest metadata (non-dict, non-string value, or >32 entries).
        bad = self.root / "bad_meta.kyo"
        base = dict(version=1, title="Test", artist="", duration_ms=1000, label_language="en",
                    pad_ms=8850, images=[])
        for invalid_meta in (["not-a-dict"], {"date": 2024}, {f"k{i}": "v" for i in range(33)}):
            with ZipFile(bad, "w") as archive:
                archive.writestr("manifest.json", json.dumps(base | {"metadata": invalid_meta}))
                archive.writestr("lyrics.json", "[]")
                archive.writestr("instrumental.opus", b"bad")
            with self.assertRaises(ValueError):
                package.read_info(bad)
