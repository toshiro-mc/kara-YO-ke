"""Loopback-only desktop counterpart for LANInteropTest. All keys and test files are temporary."""

from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import wave

from karaoke.package import pack
from karaoke.render import render
from karaoke.timeline import Project, Word
from karaoke.tv_catalog import Catalog
from karaoke.tv_server import SharingServer


with TemporaryDirectory() as directory:
    root = Path(directory).resolve()
    media = root / "songs"
    media.mkdir()
    song = media / "Test.kyo"
    video = media / "Video.mp4"
    silence = root / "silence.wav"
    with wave.open(str(silence), "wb") as track:
        track.setparams((2, 2, 48000, 0, "NONE", "NONE"))
        track.writeframes(bytes(48000 * 4))
    project = Project(
        "Ёж", "Дуэт", 1000, [Word("Тест", 200, 700)], label_language="ru",
        metadata={"title": "Ёж", "album_artist": "Дуэт", "album": "Проверка", "date": "2026"},
        metadata_fields=["title", "album_artist", "album", "year"],
    )
    pack(project, silence, [], song, root, lambda _: None, original=silence)
    # The guide mix between the backing and original must not be used for TV mixing.
    render(project, silence, [], video, root, lambda _: None, original=silence, vocal_tracks=(-7.5, 0.0))
    # A valid free box larger than the server's transfer buffer and a TLS record.
    padding = bytes(range(256)) * 12288
    with video.open("ab") as out:
        out.write((len(padding) + 8).to_bytes(4, "big") + b"free" + padding)
    snapshot = Catalog(root, "fixture", "Test").scan([(media, False)], settle=0)
    dist = root / "dist"
    dist.mkdir()
    content = bytes(range(256)) * 1025
    (dist / "Kara-YO-ke-TV-debug.apk").write_bytes(content)
    (dist / "Kara-YO-ke-TV-debug.json").write_text(json.dumps(dict(
        packageName="app.karayoke.tv", versionCode=27, versionName="0.2.7",
        sizeBytes=len(content), sha256=sha256(content).hexdigest(),
    )), encoding="utf-8")
    server = SharingServer(root, "127.0.0.1", "fixture", "Test", snapshot, port=0, discovery_port=0,
                           update_dir=dist)
    try:
        print(server.server_address[1])
        print(server.discovery_port)
        print(server.fingerprint)
        print(video.read_bytes()[12:76].hex())
        for line in sys.stdin:
            if line.startswith("approve "):
                if not server.decide(server.pending, True, pin=line.split()[1]):
                    print("declined")
                    continue
            elif line.strip() == "revoke":
                server.revoke(server.status()[2][0][0])
            else:
                break
            print("ok")
    finally:
        server.stop()
