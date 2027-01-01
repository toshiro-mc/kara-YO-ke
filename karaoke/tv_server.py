"""Opt-in LAN access. This module has no UI, converter or ML dependencies."""

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
from socketserver import TCPServer
import ssl
import threading
import time
import unicodedata

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
import ifaddr
from zeroconf import IPVersion, ServiceInfo, Zeroconf

from .tv_catalog import Snapshot, atomic_write, encode
from .tv_update import open_update


PORT = 8443
DISCOVERY_PORT = 38443
DISCOVER = re.compile(rb"KARAYOKE/1 DISCOVER ([0-9a-f]{32})")
PAIRING_SECONDS = 300
SERVICE = "_karayoke._tcp.local."
NETWORKS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")))


def _local(address):
    ip = ipaddress.IPv4Address(address)
    return any(ip in network for network in NETWORKS)


def interfaces():
    return {ip.ip: adapter.nice_name for adapter in ifaddr.get_adapters() for ip in adapter.ips
            if ip.is_IPv4 and _local(ip.ip) and not ipaddress.ip_address(ip.ip).is_loopback}


def _discovery_name(name):
    # DNS-SD labels are limited in bytes, not characters. Leave room for a conflict suffix.
    return name.encode("utf-8")[:59].decode("utf-8", "ignore").strip() or "Kara-YO-ke"


def _discovery_interface(address):
    for adapter in ifaddr.get_adapters():
        for ip in adapter.ips:
            if ip.ip == address and ip.is_IPv4:
                subnet = ipaddress.IPv4Network((address, ip.network_prefix), strict=False)
                return adapter, subnet
    raise OSError("Selected network unavailable")


def _bind_discovery(listener, sender, address, port):
    adapter, subnet = _discovery_interface(address)
    loopback = ipaddress.IPv4Address(address).is_loopback
    # A unicast bind misses directed and limited broadcasts. Restrict the wildcard
    # listener in the OS *before* bind, and fail closed if the restriction fails.
    if os.name == "nt":
        # Ws2ipdef.h. Winsock uses host order for IP_ADD_IFLIST and network
        # order for IP_UNICAST_IF. Python 3.11 does not expose these constants.
        ip_iflist, ip_add_iflist, ip_unicast_if = 28, 29, 31
        if not adapter.index:
            raise OSError("Missing interface index")
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.setsockopt(socket.IPPROTO_IP, ip_iflist, 1)
        listener.setsockopt(socket.IPPROTO_IP, ip_add_iflist, adapter.index)
        sender.setsockopt(socket.IPPROTO_IP, ip_unicast_if, adapter.index.to_bytes(4, "big"))
    elif not loopback:
        if not hasattr(socket, "SO_BINDTODEVICE"):
            raise OSError("Cannot restrict UDP discovery to the selected interface")
        for stream in (listener, sender):
            stream.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, os.fsencode(adapter.name) + b"\0")
    listener.bind((address if loopback else "", port))
    listener.settimeout(.25)
    # Ensure a PC with multiple IPv4 addresses replies from the actual HTTPS address.
    sender.bind((address, 0))
    return subnet


def _discovery_peer(address, subnet):
    ip = ipaddress.IPv4Address(address)
    return (_local(address) and ip in subnet and ip.is_loopback == subnet.is_loopback
            and (subnet.prefixlen >= 31 or ip not in (subnet.network_address, subnet.broadcast_address)))


def identity(directory: Path):
    path = directory / "server.pem"
    if not path.exists():
        key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Kara-YO-ke")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=3650))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .sign(key, hashes.SHA256()))
        atomic_write(path, cert.public_bytes(serialization.Encoding.PEM) +
                     key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    cert = x509.load_pem_x509_certificate(path.read_bytes())
    spki = cert.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    fingerprint = sha256(spki).hexdigest().upper()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(path)
    return context, fingerprint


def pairing_pin(secret, fingerprint, pairing_id):
    """Same six digits on both devices, bound to this ticket and the TLS peer."""
    data = f"Kara-YO-ke/v1\n{fingerprint}\n{pairing_id}".encode("ascii")
    tag = hmac.digest(secret.encode("ascii"), data, "sha256")
    return f"{int.from_bytes(tag[:4], 'big') % 1_000_000:06d}"


class Denied(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code


@dataclass(frozen=True)
class Request:
    pairing_id: str
    name: str
    secret_hash: str = field(repr=False)
    pin: str = field(default="", repr=False)
    approved: bool | None = None


def _digest(token):
    return sha256(token.encode()).hexdigest()


class SharingServer(ThreadingHTTPServer):
    """The UI may stop, accept or revoke while other threads are streaming."""

    request_queue_size = 16
    allow_reuse_address = False

    def __init__(self, directory: Path, address: str, library_id: str, name: str, snapshot: Snapshot,
                 port=PORT, on_pairing=None, discovery_port=None, update_dir=None):
        if not _local(address):
            raise ValueError("Select a local IPv4 address")
        self.context, self.spki_hash = identity(directory)
        self.fingerprint = " ".join(self.spki_hash[i:i + 4] for i in range(0, 16, 4))
        self.on_pairing = on_pairing
        self.database = directory / "devices.json"
        self.devices = json.loads(self.database.read_bytes()) if self.database.exists() else {}
        self.snapshot = snapshot
        self.update_dir = Path(update_dir).absolute() if update_dir is not None else Path(__file__).resolve().parents[1] / "dist"
        self.library_id = library_id
        self.name = name
        self.lock = threading.RLock()
        self.connections = {}
        self.recent = {}
        self.attempts = []
        self.pin_errors = 0
        self.pending = None
        self.deadline = 0
        self.stopped = threading.Event()
        self.announcement_error = ""
        self.discovery_port = None
        self.discovery_error = ""
        self.discovery_sockets = ()
        try:
            super().__init__((address, port), Handler)
        except OSError:
            if port != PORT:
                raise
            super().__init__((address, 0), Handler)
        self.thread = threading.Thread(target=self.serve_forever, args=(.1,), daemon=True)
        self.thread.start()
        if discovery_port is not None or not ipaddress.ip_address(address).is_loopback:
            self._start_discovery(DISCOVERY_PORT if discovery_port is None else discovery_port)
        if not ipaddress.ip_address(address).is_loopback:
            threading.Thread(target=self._announce, daemon=True).start()

    def _start_discovery(self, port):
        try:
            listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.discovery_sockets = (listener,)
            sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.discovery_sockets = listener, sender
            subnet = _bind_discovery(listener, sender, self.server_address[0], port)
            self.discovery_port = listener.getsockname()[1]
            threading.Thread(target=self._answer_discovery, args=(listener, sender, subnet), daemon=True).start()
        except Exception as error:
            self.discovery_error = str(error) or type(error).__name__
            self._close_discovery()

    def _close_discovery(self):
        for stream in self.discovery_sockets:
            stream.close()
        self.discovery_sockets = ()
        self.discovery_port = None

    def _answer_discovery(self, listener, sender, subnet):
        replies = []  # At most 16 entries, independent of the number of sources.
        name = _discovery_name(self.name)
        while not self.stopped.is_set():
            try:
                packet, peer = listener.recvfrom(64)
            except TimeoutError:
                continue
            except OSError as error:
                if getattr(error, "winerror", None) == 10040:  # WSAEMSGSIZE
                    continue
                if not self.stopped.is_set():
                    self.discovery_error = str(error)
                    self._close_discovery()
                return
            match = DISCOVER.fullmatch(packet)
            if not match or not peer[1] or not _discovery_peer(peer[0], subnet):
                continue
            now = time.monotonic()
            replies = [(at, ip) for at, ip in replies if now - at < 1]
            if len(replies) >= 16 or sum(ip == peer[0] for _, ip in replies) >= 4:
                continue
            replies.append((now, peer[0]))
            reply = encode(dict(api=1, nonce=match[1].decode("ascii"), libraryId=self.library_id,
                                name=name, port=self.server_address[1]))
            if len(reply) <= 512 and not self.stopped.is_set():
                try:
                    sender.sendto(reply, peer)
                except OSError:
                    pass  # The requester or adapter may already have disconnected.

    def _service_info(self):
        address, port = self.server_address
        return ServiceInfo(SERVICE, f"{_discovery_name(self.name)}.{SERVICE}", addresses=[socket.inet_aton(address)],
                           port=port, properties={"api": "1", "libraryId": self.library_id},
                           server=f"kyo-{self.library_id[:12]}.local.")

    def _announce(self):
        address = self.server_address[0]
        try:
            zc = Zeroconf(interfaces=[address], ip_version=IPVersion.V4Only)
            try:
                info = self._service_info()
                zc.register_service(info, allow_name_change=True)
                self.stopped.wait()
                zc.unregister_service(info)
            finally:
                zc.close()
        except Exception as error:
            self.announcement_error = str(error) or type(error).__name__

    def server_bind(self):
        # HTTPServer normally attempts reverse DNS here on the UI thread.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def verify_request(self, request, client_address):
        return _local(client_address[0]) and not self.stopped.is_set()

    def get_request(self):
        raw, addr = super().get_request()
        raw.settimeout(15)
        # Defer the handshake to the bounded worker thread, never the accept loop.
        return self.context.wrap_socket(raw, server_side=True, do_handshake_on_connect=False), addr

    def process_request(self, request, client_address):
        with self.lock:
            if len(self.connections) >= 24 or self.stopped.is_set():
                request.close()
                return
            self.connections[request] = None
        super().process_request(request, client_address)

    def shutdown_request(self, request):
        with self.lock:
            self.connections.pop(request, None)
        super().shutdown_request(request)

    def handle_error(self, request, client_address):
        # Socket timeouts, interrupted TLS handshakes and peer resets are normal.
        # BaseServer's default error handler may log request or connection details.
        pass

    @staticmethod
    def _disconnect(request):
        try:
            request.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        request.close()

    def stop(self):
        self.stopped.set()
        self._close_discovery()
        with self.lock:
            self.deadline = 0
            self.pending = None
            for request in list(self.connections):
                self._disconnect(request)
        self.shutdown()
        self.server_close()

    def has_clients(self):
        with self.lock:
            return (any(self.connections.values())
                    or self.pending is not None and self.pending.approved is not False and time.monotonic() < self.deadline
                    or any(stamp + 65 > time.monotonic() for stamp in self.recent.values()))

    def status(self):
        with self.lock:
            remaining = max(0, int(self.deadline - time.monotonic() + .999))
            if not remaining:
                self.pending = None
            public = [(device["deviceId"], device["name"]) for device in self.devices.values() if device]
            return remaining, self.pending, public

    def request_pairing(self, name, mode=None):
        if (not isinstance(name, str) or not name.strip() or len(name) > 96
                or any(unicodedata.category(char).startswith("C") for char in name)):
            raise Denied(400, "INVALID_NAME")
        if mode not in (None, "pin"):
            raise Denied(400, "INVALID_MODE")
        with self.lock:
            if self.stopped.is_set():
                raise Denied(403, "PAIRING_CLOSED")
            _, pending, _ = self.status()
            if pending and pending.approved is not False:
                raise Denied(409, "BUSY")
            now = time.monotonic()
            self.attempts = [at for at in self.attempts if now - at < 60]
            if len(self.attempts) >= 4:
                raise Denied(429, "RATE_LIMIT")
            self.attempts.append(now)
            secret, pairing_id = secrets.token_urlsafe(32), secrets.token_hex(3).upper()
            pin = pairing_pin(secret, self.spki_hash, pairing_id) if mode == "pin" else ""
            seconds = PAIRING_SECONDS if pin else 120  # Original clients cap the timeout at two minutes.
            self.deadline = now + seconds
            self.pin_errors = 0
            self.pending = candidate = Request(pairing_id, name.strip(), _digest(secret), pin)
        if self.on_pairing:
            self.on_pairing(self, candidate)
        ticket = {"pairingId": pairing_id, "pairingSecret": secret, "expiresIn": seconds}
        if pin:
            ticket["pairingMode"] = "pin"
        return ticket

    def decide(self, candidate, approve, pin=""):
        with self.lock:
            if not candidate or candidate is not self.pending or candidate.approved is not None or not self.status()[0]:
                return False
            if approve and candidate.pin:
                if not isinstance(pin, str) or not re.fullmatch("[0-9]{6}", pin):
                    return False
                if not secrets.compare_digest(pin, candidate.pin):
                    self.pin_errors += 1
                    if self.pin_errors >= 3:
                        self.pending = replace(candidate, approved=False, pin="")
                    return False
            self.pending = replace(candidate, approved=approve, pin="")
            return True

    def poll(self, pairing_id, secret, *, cancel=False):
        with self.lock:
            remaining, pending, _ = self.status()
            if not remaining or not pending or pending.pairing_id != pairing_id:
                raise Denied(410, "EXPIRED")
            if not secrets.compare_digest(pending.secret_hash, _digest(secret)):
                raise Denied(403, "INVALID_SECRET")
            if cancel:
                self.pending = None
                self.deadline = 0
                return 204, None
            if pending.approved is None:
                return 202, {"expiresIn": remaining}
            self.pending = None
            self.deadline = 0
            if not pending.approved:
                raise Denied(403, "PAIRING_DENIED")
            token, device_id = secrets.token_urlsafe(32), secrets.token_hex(16)
            devices = {**self.devices, _digest(token): {"name": pending.name, "deviceId": device_id}}
            atomic_write(self.database, encode(devices))
            self.devices = devices
            return 200, {"deviceId": device_id, "libraryId": self.library_id, "deviceToken": token}

    def authorize(self, token, connection):
        digest = _digest(token)
        with self.lock:
            if digest not in self.devices:
                raise Denied(401, "AUTH_REQUIRED")
            if not self.devices[digest] or self.stopped.is_set():
                raise Denied(403, "REVOKED")
            self.connections[connection] = digest
            self.recent[digest] = time.monotonic()

    def revoke(self, device_id):
        with self.lock:
            for digest, device in self.devices.items():
                if device and device["deviceId"] == device_id:
                    devices = {**self.devices, digest: None}
                    atomic_write(self.database, encode(devices))
                    self.devices = devices
                    self.recent.pop(digest, None)
                    for connection, active in list(self.connections.items()):
                        if active == digest:
                            self._disconnect(connection)
                    return


def byte_range(value, size):
    match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", value.strip())
    if not match or not any(match.groups()):
        return None
    left, right = match.groups()
    if left:
        start = int(left)
        stop = min(size, int(right) + 1) if right else size
    else:
        start, stop = max(0, size - int(right)), size
    return (start, stop) if start < stop else None


class Handler(BaseHTTPRequestHandler):
    server: SharingServer
    server_version = "Kara-YO-ke"
    sys_version = ""

    def log_message(self, *args):
        pass

    def end_headers(self):
        self.send_header("Connection", "close")
        super().end_headers()

    def send_error(self, code, message=None, explain=None):
        # Never echo the client's URL or parse errors, even for an unknown verb.
        if code == 501:
            code = 405
        self.error(code, "INVALID_REQUEST")

    def reply(self, status, body=b"", content_type="application/json; charset=utf-8", **headers):
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        if status not in (304, 204):
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def error(self, status, code, **headers):
        self.reply(status, encode({"code": code, "message": code.replace("_", " ").capitalize()}), **headers)

    def token(self, scheme):
        auth = self.headers.get("Authorization", "")
        if not auth.startswith(scheme + " "):
            raise Denied(401, "AUTH_REQUIRED")
        return auth[len(scheme) + 1:]

    def dispatch(self):
        if self.path == "/v1/pairings" and self.command == "POST":
            length = self.headers.get("Content-Length", "")
            if (self.headers.get_content_type() != "application/json" or "Transfer-Encoding" in self.headers
                    or not re.fullmatch(r"\d{1,4}", length) or not 0 < int(length) <= 4096):
                raise Denied(400, "INVALID_REQUEST")
            try:
                data = json.loads(self.rfile.read(int(length)).decode("utf-8"))
            except (ValueError, RecursionError):
                raise Denied(400, "INVALID_REQUEST") from None
            if not isinstance(data, dict):
                raise Denied(400, "INVALID_REQUEST")
            result = self.server.request_pairing(data.get("name"), data.get("pairingMode"))
            self.reply(202, encode(result))
        elif match := re.fullmatch(r"/v1/pairings/([A-F0-9]{6})", self.path):
            if self.command not in ("GET", "DELETE"):
                raise Denied(405, "METHOD_NOT_ALLOWED")
            status, body = self.server.poll(match[1], self.token("Pair"), cancel=self.command == "DELETE")
            self.reply(status, encode(body) if body else b"")
        elif match := re.fullmatch(r"/v1/update(?:/([0-9a-f]{64}))?", self.path):
            self.server.authorize(self.token("Bearer"), self.connection)
            if self.command != "GET":
                raise Denied(405, "METHOD_NOT_ALLOWED")
            self.update(match[1])
        elif self.path == "/v1/catalog" or self.path.startswith("/v1/songs/"):
            self.server.authorize(self.token("Bearer"), self.connection)
            if self.path == "/v1/catalog" and self.command in ("GET", "HEAD"):
                self.catalog()
            elif match := re.fullmatch(r"/v1/songs/([A-Za-z0-9_-]{1,128})/content", self.path):
                if self.command not in ("GET", "HEAD"):
                    raise Denied(405, "METHOD_NOT_ALLOWED")
                self.media(match[1])
            else:
                raise Denied(405 if self.path == "/v1/catalog" else 404, "INVALID_REQUEST")
        else:
            raise Denied(404, "NOT_FOUND")

    def do_GET(self):
        try:
            self.dispatch()
        except Denied as denied:
            self.error(denied.status, denied.code)

    do_HEAD = do_POST = do_DELETE = do_GET

    def update(self, digest):
        with open_update(self.server.update_dir) as build:
            if build is None:
                if digest is not None:
                    raise Denied(404, "NOT_FOUND")
                return self.reply(204)
            metadata, blocks = build
            if digest is None:
                return self.reply(200, encode(metadata))
            if digest != metadata["sha256"]:
                raise Denied(412, "VERSION_CHANGED")
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.android.package-archive")
            self.send_header("Content-Length", str(metadata["sizeBytes"]))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            for block in blocks:
                if self.server.stopped.is_set() or self.connection.fileno() < 0:
                    return
                self.wfile.write(block)

    def catalog(self):
        snapshot = self.server.snapshot
        compressed = any(re.fullmatch(r"gzip(?:\s*;\s*q=1(?:\.0*)?)?", tag.strip().lower())
                         for tag in self.headers.get("Accept-Encoding", "").split(","))
        tag = '"' + snapshot.revision + ("-gzip" if compressed else "") + '"'
        headers = {"ETag": tag, "Vary": "Accept-Encoding"}
        if self.headers.get("If-None-Match") == tag:
            self.reply(304, **headers)
        else:
            if compressed:
                headers["Content-Encoding"] = "gzip"
            self.reply(200, snapshot.compressed if compressed else snapshot.body, **headers)

    def media(self, song_id):
        entry = self.server.snapshot.entries.get(song_id)
        if entry is None:
            raise Denied(404, "NOT_FOUND")
        if not entry.public["available"]:
            raise Denied(503, "OFFLINE")
        tag = '"' + entry.public["fileVersion"] + '"'
        if self.headers.get("If-Match", tag if self.command == "HEAD" else None) != tag:
            raise Denied(412, "VERSION_CHANGED")
        try:
            stream = entry.open()
        except FileNotFoundError:
            raise Denied(404, "NOT_FOUND") from None
        except OSError:
            raise Denied(412, "VERSION_CHANGED") from None
        with stream:
            size = entry.public["sizeBytes"]
            start, stop = 0, size
            partial = "Range" in self.headers
            if partial:
                limits = byte_range(self.headers["Range"], size)
                if limits is None or len(self.headers.get_all("Range")) != 1:
                    self.error(416, "INVALID_RANGE", **{"Content-Range": f"bytes */{size}"})
                    return
                start, stop = limits
            stream.seek(start)
            self.send_response(206 if partial else 200)
            self.send_header("ETag", tag)
            self.send_header("Content-Type", "video/mp4" if entry.public["format"] == "mp4" else "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(stop - start))
            if partial:
                self.send_header("Content-Range", f"bytes {start}-{stop - 1}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            while start < stop and not self.server.stopped.is_set():
                chunk = stream.read(min(stop - start, 128 * 1024))
                if not chunk:
                    break
                current = self.server.snapshot.entries.get(song_id)
                info = os.fstat(stream.fileno())
                if current != entry or (info.st_size, info.st_mtime_ns) != entry.signature[2:4]:
                    return  # Abort the short transfer rather than concatenate versions.
                self.wfile.write(chunk)
                start += len(chunk)
