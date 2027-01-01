"""Verify the TV build published by the local build script before serving it."""

from contextlib import contextmanager, ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from .tv_catalog import _linked, _signature


BUILD = "Kara-YO-ke-TV-debug"
BLOCK_SIZE = 128 * 1024
MAX_SIZE = 128 * 1024 * 1024


def _artifact(stack, path, limit):
    info = path.lstat()
    if (_linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or not 0 < info.st_size <= limit):
        raise ValueError
    stream = stack.enter_context(path.open("rb"))
    opened = os.fstat(stream.fileno())
    if opened.st_nlink != 1 or _signature(info) != _signature(opened):
        raise ValueError
    return stream


def _metadata(raw):
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict) or set(data) != {"packageName", "versionCode", "versionName", "sizeBytes", "sha256"}:
        raise ValueError
    code, name, size, digest = (data[key] for key in ("versionCode", "versionName", "sizeBytes", "sha256"))
    if (data["packageName"] != "app.karayoke.tv" or type(code) is not int or not 1 <= code <= 2_100_000_000
            or not isinstance(name, str) or not name.strip() or len(name) > 64 or not name.isprintable()
            or "/" in name or "\\" in name
            or type(size) is not int or not 1 <= size <= MAX_SIZE
            or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)):
        raise ValueError
    return data


def _verified_blocks(stream, checks):
    # A rebuild can overwrite the same file during a download. Abort the
    # response before sending any bytes from a different version.
    for expected in checks:
        block = stream.read(BLOCK_SIZE)
        if sha256(block).digest() != expected:
            return
        yield block


@contextmanager
def open_update(directory):
    """Keep the verified file handle open until the HTTP response is complete."""
    with ExitStack() as stack:
        try:
            anchor = Path(directory.anchor)
            if (_linked(directory.lstat())
                    or directory.resolve(strict=True) != anchor.resolve(strict=True) / directory.relative_to(anchor)):
                raise ValueError
            manifest = _artifact(stack, directory / (BUILD + ".json"), 4096)
            data = _metadata(manifest.read(4097))
            apk = _artifact(stack, directory / (BUILD + ".apk"), data["sizeBytes"])
            remaining = data["sizeBytes"]
            digest = sha256()
            checks = []
            while remaining:
                block = apk.read(min(BLOCK_SIZE, remaining))
                if not block:
                    raise ValueError
                digest.update(block)
                checks.append(sha256(block).digest())
                remaining -= len(block)
            if apk.read(1) or digest.hexdigest() != data["sha256"]:
                raise ValueError
            apk.seek(0)
        except (OSError, ValueError, RuntimeError):
            yield None
            return
        yield data, _verified_blocks(apk, checks)
