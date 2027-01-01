import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from zipfile import ZipFile

from imageio_ffmpeg import get_ffmpeg_exe
import numpy as np
from PIL import Image

from karaoke import package
from karaoke.audio import RATE, extract_cover, read_tags, resolve_mp4_metadata, save_wav
from karaoke.timeline import Project, Word


class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_selects_attached_picture_and_ignores_regular_video(self):
        ffmpeg = [get_ffmpeg_exe(), "-nostdin", "-v", "error"]
        video = self.root / "video.mp4"
        subprocess.run([
            *ffmpeg, "-f", "lavfi", "-i", "anullsrc=d=0.2",
            "-f", "lavfi", "-i", "color=blue:s=64x48:d=0.2",
            "-metadata", "date=2024-12-01", str(video),
        ], check=True)
        out = self.root / "album %03d" / "cover.png"
        out.parent.mkdir()
        self.assertIsNone(extract_cover(video, out))
        self.assertFalse(out.exists())
        art = self.root / "art.jpg"
        Image.new("RGB", (32, 32), "red").save(art)
        attached = self.root / "attached.mp4"
        subprocess.run([
            *ffmpeg, "-i", str(video), "-i", str(art), "-map", "0", "-map", "1:v",
            "-c", "copy", "-disposition:v:1", "attached_pic", str(attached),
        ], check=True)
        self.assertEqual(extract_cover(attached, out), out)
        with Image.open(out) as image:
            self.assertEqual(image.size, (32, 32))
        tags = read_tags(attached)
        self.assertEqual(tags["year"], "2024")
        self.assertEqual(resolve_mp4_metadata(tags, None, {"date": "2025-03-04"})["date"], "2025")
        self.assertEqual(resolve_mp4_metadata(tags, ["date"], {"year": "2023"}), {"date": "2023"})

    def test_optional_field_selection_survives_project_and_package_round_trips(self):
        wav = self.root / "test.wav"
        save_wav(wav, np.zeros((2, RATE)))
        for fields in (None, [], ["artist", "comment"]):
            with self.subTest(fields=fields), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                project = Project("Test", "Artist", 1000, [Word("One", 100, 500)],
                                  metadata_fields=fields,
                                  metadata={"comment": "x" * 800} if fields else {})
                path = root / "project.json"
                project.save(path)
                self.assertEqual(Project.load(path), project)
                song = root / "test.kyo"
                package.pack(project, wav, [], song, root, lambda _: None)
                loaded = package.read_project(song)
                self.assertEqual(loaded.metadata_fields, fields)
                if fields:
                    self.assertEqual(loaded.metadata, {"comment": "x" * 512})
                with ZipFile(song) as archive:
                    manifest = json.loads(archive.read("manifest.json"))
                for data in (manifest, json.loads(path.read_text(encoding="utf-8"))):
                    self.assertEqual("metadata_fields" in data, fields is not None)

    def test_invalid_field_names_rejected_in_projects_and_kyo(self):
        path, song = self.root / "project.json", self.root / "test.kyo"
        Project("Test", "Artist", 1000, [Word("One", 100, 500)]).save(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps(data | {"metadata": None}), encoding="utf-8")
        self.assertEqual(Project.load(path).metadata, {})
        for fields in ("title", ["unknown"], ["album", "album"], [None], [{}]):
            with self.subTest(fields=fields):
                item = data | {"metadata_fields": fields}
                path.write_text(json.dumps(item), encoding="utf-8")
                with self.assertRaises(ValueError):
                    Project.load(path)
                with ZipFile(song, "w") as archive:
                    archive.writestr("manifest.json", json.dumps(item | {"pad_ms": 8900}))
                    archive.writestr("lyrics.json", "[]")
                    archive.writestr(package.AUDIO, b"test")
                with self.assertRaises(ValueError):
                    package.read_info(song)
