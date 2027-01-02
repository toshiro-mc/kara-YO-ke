import io
import os
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from karaoke import models


class Reply(io.BytesIO):
    def __init__(self, data, content_range=None):
        super().__init__(data)
        self.status = 206 if content_range else 200
        self.headers = {"Content-Range": content_range}


class ModelTests(unittest.TestCase):
    data = b"abcdefgh"

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = root / "sub" / "model.pt"
        self.part = self.target.with_suffix(".pt.part")
        self.digest = sha256(self.data).hexdigest()
        spec = ("sub/model.pt", len(self.data), self.digest, "https://example.invalid/{digest}")
        self.enterContext(patch.object(models, "ROOT", root))
        self.enterContext(patch.dict(models.WEIGHTS, {"sample": spec}))
        self.enterContext(patch.object(models, "_BLOCK", 2))
        self.enterContext(patch.object(models.time, "sleep"))
        self.open_url = self.enterContext(patch.object(models.urllib.request, "urlopen"))
        self.messages = []

    def ensure(self, verify=True):
        models.ensure("sample", self.messages.append, verify=verify)

    def test_download_progress_and_cached_verification(self):
        self.open_url.return_value = Reply(self.data)
        self.ensure()
        self.assertEqual(self.open_url.call_args.args[0].full_url, f"https://example.invalid/{self.digest}")
        self.assertEqual(self.target.read_bytes(), self.data)
        self.assertFalse(self.part.exists())
        self.assertEqual([msg.split()[-1] for msg in self.messages],
                         ["0%", "25%", "50%", "75%", "99%", "100%"])
        self.messages.clear()
        self.ensure(verify=False)
        self.assertEqual(self.messages, [])
        self.ensure()
        self.assertEqual(self.messages[-1], "Проверяю модель sample · 100%")
        self.open_url.assert_called_once()

    def test_resume_after_early_eof(self):
        self.open_url.side_effect = [Reply(b"abc"), Reply(b"defgh", "bytes 3-7/8")]
        self.ensure()
        self.assertEqual(self.open_url.call_args.args[0].get_header("Range"), "bytes=3-")
        self.assertEqual(self.target.read_bytes(), self.data)

    def test_ignored_range_restarts(self):
        self.open_url.side_effect = [Reply(b"abc"), Reply(self.data)]
        self.ensure()
        self.assertEqual(self.target.read_bytes(), self.data)

    def test_corrupt_cache_and_bad_download_are_replaced(self):
        self.target.parent.mkdir()
        self.target.write_bytes(b"corrupt!")
        self.open_url.side_effect = [Reply(b"bad data"), Reply(self.data)]
        self.ensure()
        self.assertEqual(self.target.read_bytes(), self.data)
        self.assertIsNone(self.open_url.call_args.args[0].get_header("Range"))
        self.assertEqual(sum(m.endswith("100%") for m in self.messages), 1)

    def test_outage_preserves_original_and_partial_for_next_launch(self):
        self.target.parent.mkdir()
        self.target.write_bytes(b"old")
        self.open_url.side_effect = [Reply(b"abcd"), URLError("offline"), TimeoutError()]
        with self.assertRaises(RuntimeError):
            self.ensure()
        self.assertEqual(self.open_url.call_count, 3)
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertEqual(self.part.read_bytes(), b"abcd")
        self.assertFalse(any(m.endswith("100%") for m in self.messages))
        self.open_url.side_effect = [Reply(b"efgh", "bytes 4-7/8")]
        self.ensure()
        self.assertEqual(self.target.read_bytes(), self.data)
        self.assertFalse(self.part.exists())

    def test_invalid_range_and_oversize_never_published(self):
        self.open_url.side_effect = [Reply(b"a"), Reply(b"bcdefgh", "bytes 0-6/8"),
                                     Reply(self.data + b"oops")]
        with self.assertRaises(RuntimeError):
            self.ensure()
        self.assertFalse(self.target.exists())
        self.assertFalse(self.part.exists())

    def test_http_416_restarts(self):
        self.open_url.side_effect = [Reply(b"ab"), HTTPError("url", 416, "Range", {}, None),
                                     Reply(self.data)]
        self.ensure()
        self.assertIsNone(self.open_url.call_args.args[0].get_header("Range"))
        self.assertEqual(self.target.read_bytes(), self.data)

    def test_complete_partial_can_be_verified_offline(self):
        self.target.parent.mkdir()
        self.part.write_bytes(self.data)
        self.ensure()
        self.open_url.assert_not_called()
        self.assertEqual(self.target.read_bytes(), self.data)

    def test_in_use_partial_cannot_be_overwritten(self):
        self.target.parent.mkdir()
        self.part.write_bytes(b"abcd")
        with self.part.open("a+b") as owner:
            if os.name == "nt":
                import msvcrt
                owner.seek(0)
                msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(RuntimeError):
                self.ensure()
            self.open_url.assert_not_called()
            self.assertFalse(self.target.exists())
        self.assertEqual(self.part.read_bytes(), b"abcd")
        self.open_url.return_value = Reply(b"efgh", "bytes 4-7/8")
        self.ensure()
        self.assertEqual(self.target.read_bytes(), self.data)

    def test_cancel_releases_lock_and_keeps_partial(self):
        def cancel(message):
            if message.endswith("50%"):
                raise KeyboardInterrupt

        self.open_url.side_effect = [Reply(self.data), Reply(b"efgh", "bytes 4-7/8")]
        with self.assertRaises(KeyboardInterrupt):
            models.ensure("sample", cancel)
        self.assertEqual(self.part.read_bytes(), b"abcd")
        self.assertFalse(self.target.exists())
        self.ensure()
        self.assertEqual(self.target.read_bytes(), self.data)
