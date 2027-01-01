"""Exercise the actual TLS listener using only private fixtures and loopback."""

import gzip
from hashlib import sha256
from http.client import HTTPSConnection, IncompleteRead
import ipaddress
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from imageio_ffmpeg import get_ffmpeg_exe

from karaoke import tv_update
from karaoke.tv_catalog import Catalog
from karaoke.tv_server import SERVICE, SharingServer, _discovery_peer, pairing_pin


def kyo(path, vocals=True):
    info = dict(version=1, title="Ёж", artist="Дуэт", duration_ms=10000, pad_ms=7500,
                label_language="ru", images=[])
    with zipfile.ZipFile(path, "w") as archive:
        if vocals:
            info["original"] = "original.opus"
            archive.writestr("original.opus", b"fixture")
        archive.writestr("instrumental.opus", b"backing")
        archive.writestr("lyrics.json", '[{"text":"Test","start_ms":1500,"end_ms":2000}]')
        archive.writestr("manifest.json", json.dumps(info))


def mp4(path, tracks=("KYO Instrumental", "KYO Original")):
    args = [get_ffmpeg_exe(), "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=s=128x72:r=30:d=1",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo:d=1", "-map", "0:v",
            "-metadata", "title=Тест", "-metadata", "artist=Test"]
    for index, name in enumerate(tracks):
        args += ["-map", "1:a", f"-metadata:s:a:{index}", f"handler_name={name}"]
    subprocess.run([*args, "-c:v", "libx264", "-c:a", "aac", "-movflags", "+faststart", str(path)],
                   check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class DesktopAccessTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.home / "Songs"
        self.folder.mkdir()
        self.song = self.folder / "Песня.KYO"
        kyo(self.song)
        self.state = self.home / "state"
        self.catalog = Catalog(self.state, "lib", "Desktop")
        self.roots = [(self.folder, True)]
        self.server = self.start(self.catalog.scan(self.roots, settle=0))
        self.addCleanup(lambda: self.server.stop())

    def start(self, snapshot, **options):
        server = SharingServer(self.state, "127.0.0.1", "lib", "Desktop", snapshot, port=0,
                               update_dir=self.home / "dist", **options)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.check_hostname = False
        cert = x509.load_pem_x509_certificate((self.state / "server.pem").read_bytes())
        self.context.load_verify_locations(cadata=cert.public_bytes(serialization.Encoding.PEM).decode())
        return server

    def request(self, method, path, status, *, device=None, data=None, headers=None):
        client = HTTPSConnection(*self.server.server_address, context=self.context, timeout=5)
        try:
            headers = dict(headers or {})
            if device:
                headers["Authorization"] = "Bearer " + device["deviceToken"]
            if data is not None:
                data = json.dumps(data).encode()
                headers["Content-Type"] = "application/json"
            client.request(method, path, data, headers)
            reply = client.getresponse()
            body = reply.read()
            self.assertEqual(reply.status, status, body[:200])
            return body, reply.headers
        finally:
            client.close()

    def pair(self, name="Test TV"):
        data = json.loads(self.request("POST", "/v1/pairings", 202, data={"name": name})[0])
        path = "/v1/pairings/" + data["pairingId"]
        secret = {"Authorization": "Pair " + data["pairingSecret"]}
        self.request("GET", path, 202, headers=secret)
        self.server.decide(self.server.pending, True)
        result = json.loads(self.request("GET", path, 200, headers=secret)[0])
        self.assertEqual(result["libraryId"], "lib")
        self.request("GET", path, 410, headers=secret)
        return result

    def refresh(self):
        self.server.snapshot = self.catalog.scan(self.roots, settle=0)

    def publish(self, content):
        directory = self.home / "dist"
        directory.mkdir(exist_ok=True)
        self.apk = directory / "Kara-YO-ke-TV-debug.apk"
        self.manifest = directory / "Kara-YO-ke-TV-debug.json"
        metadata = dict(packageName="app.karayoke.tv", versionCode=27, versionName="0.2.7",
                        sizeBytes=len(content), sha256=sha256(content).hexdigest())
        self.apk.write_bytes(content)
        self.manifest.write_text(json.dumps(metadata), encoding="utf-8-sig")
        return metadata

    def test_update_requires_approved_device_and_exact_build_url(self):
        device = self.pair()
        self.assertEqual(self.request("GET", "/v1/update", 204, device=device)[0], b"")
        content = b"PK" + bytes(range(256)) * 1200
        metadata = self.publish(content)
        path = "/v1/update/" + metadata["sha256"]
        for route in ("/v1/update", path):
            self.request("GET", route, 401)
            self.request("POST", route, 405, device=device)
        body, headers = self.request("GET", "/v1/update", 200, device=device)
        self.assertEqual(json.loads(body), metadata)
        self.assertEqual(headers["Cache-Control"], "no-store")
        body, headers = self.request("GET", path, 200, device=device)
        self.assertEqual(body, content)
        self.assertEqual(headers["Content-Type"], "application/vnd.android.package-archive")
        self.assertEqual(headers["Content-Length"], str(len(content)))
        for invalid in ("../state/devices.json", self.apk.name, metadata["sha256"].upper(), metadata["sha256"] + "/"):
            self.request("GET", "/v1/update/" + invalid, 404, device=device)
        self.server.revoke(device["deviceId"])
        for route in ("/v1/update", path):
            self.request("GET", route, 403, device=device)

    def test_update_rejects_bad_metadata_and_linked_files(self):
        device = self.pair()
        metadata = self.publish(b"x")
        for fields in (dict(packageName="app.other"), dict(versionCode=True), dict(versionCode=0),
                       dict(versionCode=2100000001), dict(versionName=""), dict(versionName="a" * 65),
                       dict(versionName="a\nb"), dict(sizeBytes=True), dict(sizeBytes=1.0), dict(sizeBytes=0),
                       dict(sizeBytes=134217729), dict(sizeBytes=2), dict(sha256=metadata["sha256"].upper()),
                       dict(path="some/other.apk")):
            with self.subTest(fields=fields):
                self.manifest.write_text(json.dumps({**metadata, **fields}), encoding="utf-8")
                self.request("GET", "/v1/update", 204, device=device)
        self.manifest.write_bytes(b"{")
        self.request("GET", "/v1/update", 204, device=device)
        self.publish(b"x")
        for item in (self.manifest, self.apk):
            link = self.home / item.name
            os.link(item, link)
            self.request("GET", "/v1/update", 204, device=device)
            link.unlink()
        self.apk.unlink()
        self.request("GET", "/v1/update", 204, device=device)

    def test_update_rejects_incomplete_rebuild_and_stale_digest(self):
        device = self.pair()
        old = "/v1/update/" + self.publish(b"first")["sha256"]
        self.apk.write_bytes(b"other")
        self.request("GET", "/v1/update", 204, device=device)
        self.request("GET", old, 404, device=device)
        current = "/v1/update/" + self.publish(b"other")["sha256"]
        self.request("GET", old, 412, device=device)
        self.assertEqual(self.request("GET", current, 200, device=device)[0], b"other")
        with tv_update.open_update(self.home / "dist") as (_, blocks):
            self.apk.write_bytes(b"third")
            self.assertEqual(list(blocks), [])

    def test_revocation_interrupts_update_download(self):
        device = self.pair()
        path = "/v1/update/" + self.publish(b"fixture")["sha256"]
        reading, resume = threading.Event(), threading.Event()
        original = tv_update._verified_blocks

        def delayed(*args):
            reading.set()
            resume.wait(5)
            yield from original(*args)

        with patch.object(tv_update, "_verified_blocks", delayed):
            client = HTTPSConnection(*self.server.server_address, context=self.context, timeout=5)
            try:
                client.request("GET", path, headers={"Authorization": "Bearer " + device["deviceToken"]})
                response = client.getresponse()
                self.assertEqual(response.status, 200)
                self.assertTrue(reading.wait(3))
                self.server.revoke(device["deviceId"])
                with self.assertRaises((IncompleteRead, OSError)):
                    response.read()
            finally:
                resume.set()
                client.close()

    def test_mdns_name_uses_utf8_label_limit(self):
        self.server.name = "Kara-YO-ke · " + "Компьютер" * 4
        info = self.server._service_info()
        self.assertEqual(info.type, SERVICE)
        self.assertLessEqual(len(info.name.removesuffix("." + SERVICE).encode("utf-8")), 63)
        self.assertEqual(info.parsed_addresses(), ["127.0.0.1"])
        self.assertEqual(info.port, self.server.server_address[1])
        self.assertEqual(info.properties, {b"api": b"1", b"libraryId": b"lib"})

    def test_udp_discovery_and_shutdown(self):
        self.assertIsNone(self.server.discovery_port)
        self.server.stop()
        self.server = self.start(self.catalog.snapshot, discovery_port=0)
        self.assertFalse(self.server.discovery_error, self.server.discovery_error)
        destination = ("127.0.0.1", self.server.discovery_port)
        nonce = "af40" * 8
        probe = b"KARAYOKE/1 DISCOVER " + nonce.encode()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as tv:
            tv.bind(("127.0.0.1", 0))
            tv.settimeout(.2)
            for invalid in (b"", probe.upper(), probe[:-1], probe + b"\n", probe + bytes(1024)):
                tv.sendto(invalid, destination)
            with self.assertRaises(TimeoutError):
                tv.recvfrom(1024)
            tv.settimeout(1)
            tv.sendto(probe, destination)
            payload, (ip, _) = tv.recvfrom(1024)
            self.assertLessEqual(len(payload), 512)
            self.assertEqual(ip, "127.0.0.1")
            self.assertEqual(json.loads(payload), dict(api=1, name="Desktop", nonce=nonce, libraryId="lib",
                                                       port=self.server.server_address[1]))
            self.assertIsNone(self.server.pending)
            self.assertFalse(self.server.devices)
            self.server.stop()
            self.assertIsNone(self.server.discovery_port)
            tv.settimeout(.2)
            tv.sendto(probe, destination)
            with self.assertRaises((TimeoutError, ConnectionResetError)):
                tv.recvfrom(1024)

    def test_udp_rate_limit_and_subnet_filter(self):
        local = ipaddress.IPv4Network("192.168.10.0/24")
        self.assertTrue(_discovery_peer("192.168.10.37", local))
        for ip in ("192.168.10.0", "192.168.10.255", "192.168.20.1", "127.0.0.1", "224.0.0.251"):
            self.assertFalse(_discovery_peer(ip, local))
        self.server.stop()
        self.server = self.start(self.catalog.snapshot, discovery_port=0)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as tv:
            tv.bind(("127.0.0.1", 0))
            tv.settimeout(1)
            for i in range(5):
                tv.sendto(b"KARAYOKE/1 DISCOVER " + str(i).encode() * 32,
                          ("127.0.0.1", self.server.discovery_port))
            for _ in range(4):
                tv.recvfrom(1024)
            tv.settimeout(.2)
            with self.assertRaises(TimeoutError):
                tv.recvfrom(1024)

    def test_busy_udp_port_does_not_break_https_pairing(self):
        self.server.stop()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as busy:
            busy.bind(("127.0.0.1", 0))
            self.server = self.start(self.catalog.snapshot, discovery_port=busy.getsockname()[1])
            self.assertIsNone(self.server.discovery_port)
            self.assertTrue(self.server.discovery_error)
            self.assertFalse(self.server.discovery_sockets)
            self.request("GET", "/v1/catalog", 200, device=self.pair())

    def test_pairing_guards(self):
        route = "/v1/pairings"
        self.request("POST", route, 400, data={"name": " "})
        self.request("POST", route, 400, data={"name": "TV", "pairingMode": "unsupported"})
        for action in ("deny", "cancel", "expire"):
            ticket = json.loads(self.request("POST", route, 202, data={"name": "TV"})[0])
            self.assertNotIn("pairingMode", ticket)
            self.assertEqual(ticket["expiresIn"], 120)
            self.request("POST", route, 409, data={"name": "Other TV"})
            path = route + "/" + ticket["pairingId"]
            headers = {"Authorization": "Pair " + ticket["pairingSecret"]}
            self.request("GET", path, 403, headers={"Authorization": "Pair wrong"})
            if action == "deny":
                self.server.decide(self.server.pending, False)
                self.request("GET", path, 403, headers=headers)
            elif action == "cancel":
                self.request("DELETE", path, 204, headers=headers)
            else:
                self.server.deadline = time.monotonic() - 1
            self.request("GET", path, 410, headers=headers)

    def test_pin_request_waits_for_local_confirmation(self):
        self.assertEqual(pairing_pin("abcd-efgh_1234", "A9" * 32, "23AFBC"), "198990")
        route = "/v1/pairings"
        request = {"name": "TV", "pairingMode": "pin"}
        ticket = json.loads(self.request("POST", route, 202, data=request)[0])
        self.assertEqual(set(ticket), {"pairingMode", "pairingId", "pairingSecret", "expiresIn"})
        self.assertEqual(ticket["pairingMode"], "pin")
        self.assertEqual(ticket["expiresIn"], 300)
        path = route + "/" + ticket["pairingId"]
        headers = {"Authorization": "Pair " + ticket["pairingSecret"]}
        pending = self.server.pending
        self.assertRegex(pending.pin, "^[0-9]{6}$")
        self.assertNotIn("pin=", repr(pending))
        pin = pairing_pin(ticket["pairingSecret"], self.server.spki_hash, ticket["pairingId"])
        self.assertEqual(pin, pending.pin)
        for invalid in ("", "123", "abcdef", "１２３４５６", None):
            self.assertFalse(self.server.decide(pending, True, invalid))
        self.assertEqual(self.server.pin_errors, 0)
        waiting = json.loads(self.request("GET", path, 202, headers=headers)[0])
        self.assertEqual(set(waiting), {"expiresIn"})
        self.assertEqual(self.server.devices, {})
        self.assertTrue(self.server.decide(pending, True, pin))
        self.assertFalse(self.server.decide(pending, True, pin))
        result = json.loads(self.request("GET", path, 200, headers=headers)[0])
        self.request("GET", path, 410, headers=headers)
        self.request("GET", "/v1/catalog", 200, device=result)
        self.assertNotIn("pin", (self.state / "devices.json").read_text())

    def test_pin_rejection_expiry_and_stale_dialog(self):
        route = "/v1/pairings"
        request = {"name": "TV", "pairingMode": "pin"}
        ticket = json.loads(self.request("POST", route, 202, data=request)[0])
        pending = self.server.pending
        for _ in range(3):
            self.assertFalse(self.server.decide(pending, True, "000000" if pending.pin != "000000" else "111111"))
        self.assertFalse(self.server.decide(pending, True, pending.pin))
        self.request("GET", route + "/" + ticket["pairingId"], 403,
                     headers={"Authorization": "Pair " + ticket["pairingSecret"]})
        self.server.request_pairing("Room", "pin")
        current = self.server.pending
        self.assertFalse(self.server.decide(pending, True, current.pin))
        self.server.deadline = time.monotonic() - 1
        self.assertFalse(self.server.decide(current, True, current.pin))
        self.assertEqual(self.server.devices, {})

    def test_pairing_prompts_are_rate_limited(self):
        prompts = []
        self.server.on_pairing = lambda server, candidate: prompts.append(candidate)
        for _ in range(4):
            self.server.request_pairing("Room", "pin")
            self.assertTrue(self.server.decide(prompts[-1], False))
        self.request("POST", "/v1/pairings", 429, data={"name": "Spam"})
        self.assertEqual(len(prompts), 4)
        with patch("karaoke.tv_server.time.monotonic", return_value=time.monotonic() + 61):
            self.server.request_pairing("Room", "pin")
        self.assertEqual(len(prompts), 5)

    def test_device_persistence_revocation_and_identity(self):
        first, second = self.pair(), self.pair("Other TV")
        self.assertNotEqual(first["deviceToken"], second["deviceToken"])
        self.assertNotIn(first["deviceToken"], (self.state / "devices.json").read_text(encoding="utf-8"))
        self.server.revoke(first["deviceId"])
        fingerprint = self.server.fingerprint
        self.server.stop()
        self.server = self.start(self.catalog.snapshot)
        self.assertEqual(self.server.fingerprint, fingerprint)
        cert = x509.load_pem_x509_certificate((self.state / "server.pem").read_bytes())
        key = cert.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        self.assertEqual(fingerprint.replace(" ", ""), sha256(key).hexdigest()[:16].upper())
        self.request("GET", "/v1/catalog", 403, device=first)
        self.request("GET", "/v1/catalog", 200, device=second)

    def test_revoke_closes_only_the_active_device(self):
        first, second = self.pair(), self.pair("Other TV")
        entry = next(iter(self.server.snapshot.entries.values()))
        path = f"/v1/songs/{entry.public['songId']}/content"
        reading, resume = threading.Event(), threading.Event()
        original_open = type(entry).open

        def delayed_open(item):
            stream = original_open(item)
            reading.set()
            resume.wait(5)
            return stream

        with patch.object(type(entry), "open", delayed_open):
            client = HTTPSConnection(*self.server.server_address, context=self.context, timeout=5)
            try:
                client.request("GET", path, headers={"Authorization": "Bearer " + first["deviceToken"],
                                                     "If-Match": f'"{entry.public["fileVersion"]}"'})
                self.assertTrue(reading.wait(3))
                self.server.revoke(first["deviceId"])
                with self.assertRaises(OSError):
                    client.getresponse()
                self.request("GET", "/v1/catalog", 200, device=second)
            finally:
                resume.set()
                client.close()

    def test_catalog_cache_and_isolation(self):
        device = self.pair()
        self.request("GET", "/v1/catalog", 401)
        self.request("GET", "/v1/songs/invalid/content", 404, device=device)
        self.request("GET", "/v1/songs/../../sample/content", 404, device=device)
        self.request("POST", "/v1/catalog", 405, device=device)
        self.request("PUT", "/v1/catalog", 405, device=device)
        body, plain = self.request("GET", "/v1/catalog", 200, device=device)
        self.assertNotIn(str(self.home), body.decode())
        compressed, zipped = self.request("GET", "/v1/catalog", 200, device=device, headers={"Accept-Encoding": "gzip"})
        self.assertEqual(gzip.decompress(compressed), body)
        self.assertNotEqual(plain["ETag"], zipped["ETag"])
        self.assertEqual(zipped["Vary"], "Accept-Encoding")
        empty, _ = self.request("GET", "/v1/catalog", 304, device=device,
                                headers={"Accept-Encoding": "gzip", "If-None-Match": zipped["ETag"]})
        self.assertEqual(empty, b"")
        song, = json.loads(body)["songs"]
        self.assertEqual(song["durationMs"], 17500)
        self.assertTrue(song["hasVocals"])
        self.song.unlink()
        self.refresh()
        latest, _ = self.request("GET", "/v1/catalog", 200, device=device, headers={"If-None-Match": plain["ETag"]})
        self.assertEqual(json.loads(latest)["songs"], [])

    def test_catalog_head_checks_authorization_without_media_or_payload(self):
        device = self.pair()
        self.request("HEAD", "/v1/catalog", 401)
        entry = next(iter(self.server.snapshot.entries.values()))
        with patch.object(type(entry), "open", side_effect=AssertionError("Opened media during a catalog check")):
            for encoding in ("identity", "gzip"):
                with self.subTest(encoding=encoding):
                    headers = {"Accept-Encoding": encoding}
                    content, full = self.request("GET", "/v1/catalog", 200, device=device, headers=headers)
                    empty, head = self.request("HEAD", "/v1/catalog", 200, device=device, headers=headers)
                    self.assertEqual(empty, b"")
                    self.assertEqual(int(head["Content-Length"]), len(content))
                    for field in ("ETag", "Content-Type", "Content-Encoding", "Vary", "Cache-Control"):
                        self.assertEqual(head.get(field), full.get(field))
                    self.request("HEAD", "/v1/catalog", 304, device=device,
                                 headers={**headers, "If-None-Match": head["ETag"]})
        self.server.revoke(device["deviceId"])
        self.request("HEAD", "/v1/catalog", 403, device=device)

    def test_mp4_and_ranges(self):
        device = self.pair()
        path = self.folder / "Song.mp4"
        mp4(path)
        mp4(self.folder / "Languages.MP4", ("English", "Russian"))
        self.refresh()
        songs = {song["fileStem"]: song for song in json.loads(self.server.snapshot.body)["songs"]}
        self.assertFalse(songs["Languages"]["hasVocals"])
        song = songs["Song"]
        self.assertEqual(song["audioTracks"], {"instrumental": 0, "original": 1})
        self.assertEqual((song["title"], song["artist"], song["durationMs"]), ("Тест", "Test", 1000))
        url = f"/v1/songs/{song['songId']}/content"
        media = path.read_bytes()
        _, meta = self.request("HEAD", url, 200, device=device)
        self.assertEqual(meta["ETag"], f'"{song["fileVersion"]}"')
        self.assertEqual(int(meta["Content-Length"]), len(media))
        self.assertEqual(meta["Content-Type"], "video/mp4")
        self.request("GET", url, 412, device=device, headers={"If-Match": '"old"'})
        match = {"If-Match": meta["ETag"]}
        body, _ = self.request("GET", url, 200, device=device, headers=match)
        self.assertEqual(body, media)
        for value, expected in (("4-13", media[4:14]), ("17-", media[17:]), ("-9", media[-9:])):
            part, headers = self.request("GET", url, 206, device=device, headers={**match, "Range": "bytes=" + value})
            self.assertEqual(part, expected)
            self.assertEqual(int(headers["Content-Length"]), len(expected))
            self.assertTrue(headers["Content-Range"].endswith("/" + str(len(media))))
        for value in ("-0", "1-0", "0-2,4-5", f"{len(media)}-"):
            _, headers = self.request("GET", url, 416, device=device, headers={**match, "Range": "bytes=" + value})
            self.assertEqual(headers["Content-Range"], f"bytes */{len(media)}")

    def test_index_and_changed_file(self):
        device = self.pair()
        nested = self.folder / "Nested"
        nested.mkdir()
        kyo(nested / "Test.kyo", False)
        for name in (".karaoke-123", "build", "Editing.karaoke"):
            hidden = self.folder / name
            hidden.mkdir()
            kyo(hidden / "private.kyo")
        kyo(self.folder / "incomplete.part.kyo")
        (self.folder / "broken.kyo").write_bytes(b"bad")
        (self.folder / "hidden.txt").write_text("private")
        self.roots.append((nested, False))
        self.refresh()
        self.assertEqual(len(self.server.snapshot.entries), 2)
        self.assertEqual(len(self.catalog.errors), 1)
        old_id = next(k for k, e in self.server.snapshot.entries.items() if e.path == self.song)
        self.song = self.song.rename(self.folder / "renamed.kyo")
        self.catalog = Catalog(self.state, "lib", "Desktop")
        self.refresh()
        self.assertEqual(self.server.snapshot.entries[old_id].path, self.song)
        old_version = self.server.snapshot.entries[old_id].public["fileVersion"]
        url = f"/v1/songs/{old_id}/content"
        headers = {"If-Match": f'"{old_version}"'}
        replacement = self.home / "replacement.kyo"
        kyo(replacement)
        self.assertEqual(self.song.stat().st_size, replacement.stat().st_size)
        replacement.replace(self.song)
        self.request("GET", url, 412, device=device, headers=headers)
        self.refresh()
        self.assertNotEqual(self.server.snapshot.entries[old_id].public["fileVersion"], old_version)
        self.request("GET", url, 412, device=device, headers=headers)
        moved = self.folder.rename(self.home / "disconnected")
        self.refresh()
        self.assertEqual(len(self.server.snapshot.entries), 2)
        self.request("HEAD", url, 503, device=device)
        moved.rename(self.folder)
        self.refresh()
        self.request("HEAD", url, 200, device=device)

    def test_link_or_reparse_point_never_served(self):
        device = self.pair()
        song_id, = self.server.snapshot.entries
        route = f"/v1/songs/{song_id}/content"
        with patch("karaoke.tv_catalog._linked", return_value=True):
            self.request("HEAD", route, 412, device=device)
            self.refresh()
            self.request("HEAD", route, 503, device=device)

    def test_changing_files_are_not_published_mid_copy(self):
        fresh = self.folder / "Copy.kyo"
        kyo(fresh)
        with patch("karaoke.tv_catalog.time.sleep", side_effect=lambda _: fresh.write_bytes(b"partial")):
            self.refresh()
        self.assertEqual(len(self.server.snapshot.entries), 1)
        self.assertEqual(self.catalog.errors[0][0], fresh)
