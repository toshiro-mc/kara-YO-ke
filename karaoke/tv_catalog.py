"""Read-only publication index. Only the public metadata enters the wire format."""

from collections import Counter
from dataclasses import dataclass
import gzip
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import struct
import tempfile
import time
import unicodedata
from uuid import uuid4

from . import package


def encode(data) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")


def atomic_write(path: Path, data: bytes):
    """Both the private server identity and the index require atomic replacement."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def _atoms(stream, start, end):
    """Bounded ISO BMFF box walk. Never read media data or embedded artwork."""
    for _ in range(4096):
        if start == end:
            return
        if start + 8 > end:
            break
        stream.seek(start)
        size, kind = struct.unpack(">I4s", stream.read(8))
        if size == 1:
            size, = struct.unpack(">Q", stream.read(8))
        stop = start + size if size else end
        if not stream.tell() <= stop <= end:
            break
        yield kind, stream.tell(), stop
        start = stop
    raise ValueError("Invalid MP4 box")


def _mp4(path: Path):
    # The desktop distribution has ffmpeg but no ffprobe. The moov box contains
    # duration, audio handler labels and the usual iTunes title and artist tags.
    duration = 0
    tracks, tags = [], {}
    video = False
    with path.open("rb") as stream:
        def fields(start, end, size):
            if size < 0 or end - start < size:
                raise ValueError("Incomplete MP4 metadata")
            stream.seek(start)
            return stream.read(size)

        def children(bounds, kind, skip=0):
            for name, pos, end in _atoms(stream, bounds[0] + skip, bounds[1]):
                if name == kind:
                    yield pos, end

        root = (0, os.fstat(stream.fileno()).st_size)
        movie = next(children(root, b"moov"), None)
        if movie is None:
            raise ValueError("Missing MP4 metadata")
        for pos, end in children(movie, b"mvhd"):
            extended = fields(pos, end, 1) == b"\x01"
            offset, size, fmt = (20, 12, ">IQ") if extended else (12, 8, ">II")
            scale, ticks = struct.unpack(fmt, fields(pos + offset, end, size))
            if scale:
                duration = ticks * 1000 // scale
        for track in children(movie, b"trak"):
            for media in children(track, b"mdia"):
                for pos, end in children(media, b"hdlr"):
                    handler = fields(pos, end, 24)[8:12]
                    if handler == b"vide":
                        video = True
                    elif handler == b"soun":
                        tracks.append(stream.read(min(128, end - pos - 24)).split(b"\0", 1)[0])
        if not (video and tracks and 0 < duration < 2**63):
            raise ValueError("Missing MP4 audio, video or duration")
        for user in children(movie, b"udta"):
            for meta in children(user, b"meta"):
                for items in children(meta, b"ilst", skip=4):
                    for tag, pos, end in _atoms(stream, *items):
                        if tag in (b"\xa9nam", b"\xa9ART", b"aART"):
                            for start, stop in children((pos, end), b"data"):
                                raw = fields(start + 8, stop, min(2048, stop - start - 8))
                                tags[tag] = " ".join(raw.decode("utf-8", "replace").split())[:512]

    mapping = {}
    if tracks.count(b"KYO Instrumental") == 1 and tracks.count(b"KYO Original") == 1:
        mapping = {"instrumental": tracks.index(b"KYO Instrumental"), "original": tracks.index(b"KYO Original")}
    title = tags.get(b"\xa9nam")
    artist = tags.get(b"\xa9ART") or tags.get(b"aART")
    return title, artist, duration, mapping


def _clean(text):
    # One malformed tag must not make Android reject the entire catalog.
    return "".join(char for char in text if unicodedata.category(char) != "Cc").strip()


def _metadata(path):
    fmt = path.suffix[1:].lower()
    tracks = {}
    if fmt == "kyo":
        with package._open(path) as (_, data):
            title, artist = data["title"], data["artist"]
            duration = data["duration_ms"] + data["pad_ms"]
            vocals = "original" in data
    else:
        title, artist, duration, tracks = _mp4(path)
        vocals = bool(tracks)
    stem = _clean(path.stem)
    if not stem or "\\" in stem:
        raise ValueError("Invalid filename")
    left, sep, right = stem.partition(" - ")
    result = dict(title=_clean(title or "") or right.strip() or stem,
                  artist=_clean(artist or "") or (left.strip() if sep else ""),
                  durationMs=duration, hasVocals=vocals, fileStem=stem, format=fmt)
    if tracks:
        result["audioTracks"] = tracks
    encode(result)  # Reject unpaired surrogates in untrusted strings per file.
    return result


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _signature(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _allowed_folder(path):
    name = path.name.casefold()
    return not (name.startswith(".") or name.endswith(".karaoke") or name in {"build", "dist", "__pycache__"})


def _validate_root(root):
    # Resolve the volume separately so Windows drive mappings can expand to UNC.
    anchor = Path(root.anchor)
    if (_linked(root.lstat()) or not _allowed_folder(root)
            or root.resolve(strict=True) != anchor.resolve(strict=True) / root.relative_to(anchor)):
        raise OSError("Unpublished folder")


def _files(root, recursive, directories, errors):
    pending = [root]
    while pending:
        folder = pending.pop()
        if not _allowed_folder(folder) or _linked(folder.lstat()):
            continue
        directories.add(str(folder))
        for path in folder.iterdir():
            if path.name.startswith((".", "~")):
                continue
            try:
                info = path.lstat()
            except OSError as error:
                errors.append((path, str(error)))
                continue
            if _linked(info):
                continue
            if recursive and stat.S_ISDIR(info.st_mode):
                pending.append(path)
            if (stat.S_ISREG(info.st_mode) and path.suffix.casefold() in (".kyo", ".mp4")
                    and not path.stem.casefold().endswith((".part", ".tmp", ".temp"))):
                yield path, _signature(info)


@dataclass(frozen=True)
class Entry:
    root: Path
    path: Path
    signature: tuple
    public: dict

    def verify(self, stream=None):
        # Recheck the entire route on open, including the selected root. Also
        # verify the descriptor, since the path can change between stat and open.
        _validate_root(self.root)
        if not self.path.is_relative_to(self.root):
            raise OSError("Unpublished path")
        # A mapped drive may resolve to its UNC name. Compare in the same namespace.
        if self.path.resolve(strict=True) != self.root.resolve(strict=True) / self.path.relative_to(self.root):
            raise OSError("Unpublished path")
        for part in self.path.relative_to(self.root).parents:
            if _linked((self.root / part).lstat()):
                raise OSError("Unpublished folder")
        info = self.path.lstat()
        if (_linked(info) or not stat.S_ISREG(info.st_mode) or _signature(info) != self.signature
                or stream is not None and _signature(os.fstat(stream.fileno())) != self.signature):
            raise OSError("File changed")

    def open(self):
        self.verify()
        stream = self.path.open("rb")
        try:
            self.verify(stream)
            return stream
        except Exception:
            stream.close()
            raise


class Catalog:
    """One writer, immutable snapshots. Keep last good entries per unavailable root."""

    def __init__(self, state: Path, library_id: str, name: str):
        self.cache = state / "index.json"
        self.library_id = library_id
        self.name = name
        try:
            self.previous = [
                Entry(Path(root), Path(path), tuple(sig), meta)
                for root, path, sig, meta in json.loads(self.cache.read_bytes())
            ]
        except (OSError, ValueError, TypeError, KeyError):
            self.previous = []
        self.errors = []
        self.directories = set()
        self.snapshot = None

    def scan(self, roots, settle=.5):
        old_paths = {e.path: e for e in self.previous}
        by_file = {e.signature[:2]: e for e in self.previous}
        old_counts = Counter(e.signature[:2] for e in self.previous)
        errors, directories, candidates, offline = [], set(), {}, {}
        for folder, recursive in roots:
            root = Path(folder).absolute()
            try:
                _validate_root(root)
                items = list(_files(root, recursive, directories, errors))
                root.stat()  # A disconnected mount can also return an empty iterator.
            except OSError as error:
                errors.append((root, str(error)))
                for entry in self.previous:
                    if entry.root == root and (recursive or entry.path.parent == root):
                        offline[entry.path] = entry
                continue
            for path, sig in items:
                candidates.setdefault(path, (root, sig))

        # Wait once for the batch, then verify every new or changed file again.
        if any(path not in old_paths or old_paths[path].signature != sig
               for path, (_, sig) in candidates.items()):
            time.sleep(settle)
        new_counts = Counter(sig[:2] for _, sig in candidates.values())
        entries = {}
        for path, (root, sig) in candidates.items():
            previous = old_paths.get(path)
            if previous is None and sig[1] and new_counts[sig[:2]] == old_counts[sig[:2]] == 1:
                previous = by_file[sig[:2]]
                if previous.path in candidates or previous.path in offline or previous.signature[2:4] != sig[2:4]:
                    previous = None
            try:
                if previous and previous.path == path and previous.signature == sig:
                    public = dict(previous.public, available=True)
                else:
                    entry = Entry(root, path, sig, {})
                    entry.verify()
                    metadata = _metadata(path)
                    entry.verify()
                    song_id = previous.public["songId"] if previous else uuid4().hex
                    version = previous.public["fileVersion"] if previous and previous.signature == sig else uuid4().hex
                    public = dict(metadata, songId=song_id, fileVersion=version, sizeBytes=sig[2], available=True)
                entries[public["songId"]] = Entry(root, path, sig, public)
            except (OSError, ValueError, struct.error, OverflowError) as error:
                errors.append((path, str(error)))
        for path, entry in offline.items():
            if path not in candidates:
                public = dict(entry.public, available=False)
                entries[public["songId"]] = Entry(entry.root, path, entry.signature, public)

        ordered = [entries[key] for key in sorted(entries)]
        content = dict(schemaVersion=1, libraryId=self.library_id, name=self.name,
                       songs=[e.public for e in ordered])
        revision = sha256(encode(content)).hexdigest()
        if self.snapshot is None or self.snapshot.revision != revision or self.snapshot.entries != entries:
            atomic_write(self.cache, encode([[str(e.root), str(e.path), e.signature, e.public] for e in ordered]))
            self.snapshot = Snapshot(revision, entries, encode(dict(content, revision=revision)))
        self.previous = ordered
        self.directories = directories
        self.errors = errors
        return self.snapshot


class Snapshot:
    def __init__(self, revision, entries, body):
        self.revision = revision
        self.entries = entries
        self.available = sum(e.public["available"] for e in entries.values())
        self.body = body
        self.compressed = gzip.compress(body, compresslevel=4, mtime=0)
