from dataclasses import replace
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from karaoke.pipeline import _BuiltArtifact, _publish, _publish_artifacts


class PublicationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.work = self.root / "staging" / "work"
        self.work.mkdir(parents=True)
        self.audio = self.root / "library"
        self.video = self.root / "videos"
        self.kyo = self.work / "video.kyo"
        self.mp4 = self.work / "video.mp4"
        self.kyo.write_bytes(b"karaoke")
        self.mp4.write_bytes(b"video")
        self.pair = [
            _BuiltArtifact(self.kyo, None, self.audio, "Song", "kyo"),
            _BuiltArtifact(self.mp4, None, self.video, "Song", "mp4"),
        ]

    def tearDown(self):
        self.assertEqual(list(self.root.rglob("*.part")), [])

    def test_existing_project_cannot_lend_its_backing_to_a_standalone_video(self):
        old = self.video / "Song.karaoke" / "instrumental.wav"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"another song")
        first = _publish_artifacts(self.pair, self.work, lambda *_: None)
        self.assertEqual(first, self.audio / "Song (2).kyo")
        self.assertEqual(first.read_bytes(), b"karaoke")
        self.assertEqual((self.video / "Song (2).mp4").read_bytes(), b"video")
        self.assertFalse((self.video / "Song.mp4").exists())
        self.assertEqual(old.read_bytes(), b"another song")

    def test_duplicate_target_is_rejected_before_publication(self):
        with self.assertRaises(ValueError):
            _publish_artifacts([self.pair[0]] * 2, self.work, lambda *_: None)
        self.assertFalse(self.audio.exists())

    def test_existing_poster_reserves_the_version_for_all_outputs(self):
        self.video.mkdir()
        (self.video / "Song.jpg").write_bytes(b"keep")
        poster = self.work / "poster.jpg"
        poster.write_bytes(b"new")
        self.pair[1] = replace(self.pair[1], poster_file=poster, poster_suffix="")
        result = _publish_artifacts(self.pair, self.work, lambda *_: None)
        self.assertEqual(result, self.audio / "Song (2).kyo")
        self.assertEqual((self.video / "Song (2).mp4").read_bytes(), b"video")
        self.assertEqual((self.video / "Song (2).jpg").read_bytes(), b"new")
        self.assertEqual((self.video / "Song.jpg").read_bytes(), b"keep")

    def test_late_poster_collision_rolls_back_both_media_files(self):
        other = self.video / "Song-poster.jpg"
        poster = self.work / "poster.jpg"
        poster.write_bytes(b"new")
        self.pair[1] = replace(self.pair[1], poster_file=poster, poster_suffix="-poster")

        def claim_poster(*_):
            if (self.video / "Song.mp4").exists():
                other.write_bytes(b"another writer")

        with self.assertRaises(FileExistsError):
            _publish_artifacts(self.pair, self.work, claim_poster)
        self.assertEqual(other.read_bytes(), b"another writer")
        self.assertEqual(list(self.video.iterdir()), [other])
        self.assertEqual(list(self.audio.iterdir()), [])

    def test_invalid_second_destination_leaves_no_first_result(self):
        self.video.write_bytes(b"existing file")
        with self.assertRaises(OSError):
            _publish_artifacts(self.pair, self.work, lambda *_: None)
        self.assertEqual(self.video.read_bytes(), b"existing file")
        self.assertEqual(list(self.audio.iterdir()), [])

    def test_late_collision_preserves_competing_writer_and_rolls_back_first_file(self):
        other = self.video / "Song.mp4"

        def compete(*_):
            if (self.audio / "Song.kyo").exists():
                other.write_bytes(b"another writer")

        with self.assertRaises(FileExistsError):
            _publish_artifacts(self.pair, self.work, compete)
        self.assertEqual(other.read_bytes(), b"another writer")
        self.assertEqual(list(self.audio.iterdir()), [])

    def test_project_appearing_during_copy_blocks_standalone_video(self):
        project = self.video / "Song.karaoke"

        def compete(*_):
            if (self.audio / "Song.kyo").exists():
                project.mkdir()

        with self.assertRaises(FileExistsError):
            _publish_artifacts(self.pair, self.work, compete)
        self.assertTrue(project.is_dir())
        self.assertFalse((self.video / "Song.mp4").exists())
        self.assertEqual(list(self.audio.iterdir()), [])

    def test_rollback_leaves_replaced_results_alone(self):
        first = self.audio / "Song.kyo"

        def cancel(*_):
            if first.exists():
                first.rename(self.audio / "moved.kyo")
                first.write_bytes(b"replacement")
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            _publish_artifacts(self.pair, self.work, cancel)
        self.assertEqual(first.read_bytes(), b"replacement")
        self.assertEqual(list(self.video.iterdir()), [])

    def test_project_rollback_keeps_unrelated_files(self):
        project = self.work / "project"
        project.mkdir()
        (project / "instrumental.wav").write_bytes(b"backing")
        folder = self.work.parent / "Song.karaoke"
        extra = folder / "notes.txt"

        def cancel(*_):
            if (folder / "instrumental.wav").exists():
                extra.write_bytes(b"keep")
                raise KeyboardInterrupt

        artifact = _BuiltArtifact(self.mp4, project, self.work.parent, "Song", "mp4")
        with self.assertRaises(KeyboardInterrupt):
            _publish_artifacts([artifact], self.work, cancel)
        self.assertEqual(list(folder.iterdir()), [extra])
        self.assertEqual(extra.read_bytes(), b"keep")

    def test_project_rollback_removes_empty_project_on_failed_local_video_move(self):
        project = self.work / "project"
        project.mkdir()
        (project / "project.json").touch()
        self.mp4.unlink()
        with self.assertRaises(FileNotFoundError):
            _publish(self.work, self.work.parent, "Song", True)
        self.assertFalse((self.work.parent / "Song.karaoke").exists())

    def test_cancel_during_staged_copy_cleans_parts(self):
        calls = 0

        def cancel(percent, _):
            nonlocal calls
            self.assertEqual(percent, 99)
            calls += 1
            if calls == 3:
                raise KeyboardInterrupt

        with patch("karaoke.pipeline._COPY_CHUNK", 2), self.assertRaises(KeyboardInterrupt):
            _publish_artifacts(self.pair, self.work, cancel)
        self.assertEqual(list(self.audio.iterdir()), [])
        self.assertFalse(self.video.exists())
