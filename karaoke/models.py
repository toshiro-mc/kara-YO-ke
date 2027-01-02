"""Fixed model URLs and local cache; audio and lyrics are never submitted."""
from collections.abc import Callable
from hashlib import sha256
from http.client import HTTPException
import os
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
import urllib.request

ROOT = Path(__file__).resolve().parents[1] / ".models"
SEPARATOR = "Mel-Band RoFormer"

WEIGHTS = {
    SEPARATOR: (
        "MelBandRoformer.ckpt", 913106900,
        "87201f4d31afb5bc79993230fc49446918425574db48c01c405e44f365c7559e",
        "https://huggingface.co/KimberleyJSN/melbandroformer/resolve/"
        "ac9b0614ab3cd7f77219e18ba494dfd93956c348/MelBandRoformer.ckpt",
    ),
    "MMS": (
        "hub/checkpoints/model.pt", 1262047414,
        "20ef12963ab4924bef49ac4fc7f58ad5da2ee43b2c11bc8c853c9b90ecdbc680",
        "https://dl.fbaipublicfiles.com/mms/torchaudio/ctc_alignment_mling_uroman/model.pt",
    ),
    "turbo": (
        "large-v3-turbo.pt", 1617941637,
        "aff26ae408abcba5fbf8813c21e62b0941638c5f6eebfb145be0c9839262a19a",
        "https://openaipublic.azureedge.net/main/whisper/models/{digest}/large-v3-turbo.pt",
    ),
    "small": (
        "small.pt", 483617219,
        "9ecf779972d90ba49c06d968637d720dd632c55bbf19d441fb42bf17a411e794",
        "https://openaipublic.azureedge.net/main/whisper/models/{digest}/small.pt",
    ),
}


_BLOCK = 1024 * 1024
_ATTEMPTS = 3


class _InvalidDownload(Exception):
    """The partial file must be discarded before retrying."""


def _read_hash(stream, report):
    check = sha256()
    stream.seek(0)
    while block := stream.read(_BLOCK):
        check.update(block)
        report(stream.tell())
    return check


def _fetch(stream, url: str, size: int, report):
    """Append only when the server confirms the exact requested byte range."""
    offset = stream.seek(0, os.SEEK_END)
    if offset > size:
        stream.truncate(0)
        offset = 0
    if offset == size:
        return _read_hash(stream, report)
    report(offset)
    request = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
    if offset:
        request.add_header("Range", f"bytes={offset}-")
    with urllib.request.urlopen(request, timeout=90) as response:
        if response.status == 206:
            if response.headers.get("Content-Range") != f"bytes {offset}-{size - 1}/{size}":
                raise _InvalidDownload("Сервер вернул неверный диапазон данных.")
        elif response.status == 200:
            # Some CDNs ignore Range and send the complete object instead.
            stream.truncate(0)
        else:
            raise HTTPException(f"HTTP {response.status}")
        check = _read_hash(stream, lambda _: None)
        while block := response.read(_BLOCK):
            if stream.tell() + len(block) > size:
                raise _InvalidDownload("Файл модели больше ожидаемого.")
            stream.write(block)
            check.update(block)
            report(stream.tell())
        if stream.tell() != size:
            raise ConnectionError("Загрузка прервалась.")
        return check


def download(target: Path, size: int, digest: str, url: str, description: str,
             progress: Callable[[int, str], None], verify: bool = True):
    """Download only to a sibling partial file and publish after verification."""
    previous = None

    def report(count):
        nonlocal previous
        percent = min(99, count * 100 // size)
        message = f"{label} · {percent}%"
        if message != previous:
            progress(percent, message)
            previous = message

    if target.is_file() and target.stat().st_size == size:
        if not verify:
            return
        label = f"Проверяю {description}"
        report(0)
        with target.open("rb") as file:
            if _read_hash(file, report).hexdigest() == digest:
                progress(100, f"{label} · 100%")
                return

    part = target.with_suffix(target.suffix + ".part")
    if part.is_symlink():
        raise RuntimeError(f"Вместо файла загрузки найдена ссылка: {part}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(1, _ATTEMPTS + 1):
            label = f"Загружаю {description}"
            if attempt > 1:
                label += f" (попытка {attempt}/{_ATTEMPTS})"
                time.sleep(attempt - 1)
            try:
                # Create beside the destination so Windows inherits its ACL.
                # The OS releases the lock even if setup is interrupted.
                with part.open("a+b") as stream:
                    if os.name == "nt":
                        import msvcrt
                        stream.seek(0)
                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    check = _fetch(stream, url.format(digest=digest), size, report)
                    if check.hexdigest() != digest:
                        raise _InvalidDownload("Контрольная сумма SHA-256 не совпадает.")
            except (HTTPException, URLError, ConnectionError, TimeoutError, _InvalidDownload) as err:
                if isinstance(err, HTTPError):
                    err.close()
                if isinstance(err, _InvalidDownload) or (isinstance(err, HTTPError) and err.code == 416):
                    # A corrupt prefix or unsupported range needs a fresh start.
                    part.unlink(missing_ok=True)
                if attempt == _ATTEMPTS:
                    raise RuntimeError(f"Не удалось загрузить {description}. {err}") from err
                continue
            part.replace(target)
            progress(100, f"{label} · 100%")
            return
    except OSError as err:
        raise RuntimeError(f"Не удалось сохранить {description}. Проверьте доступ и место на диске. {err}") from err


def ensure(name: str, progress: Callable[[str], None], verify: bool = False):
    relative, size, digest, url = WEIGHTS[name]
    download(ROOT / relative, size, digest, url, f"модель {name}",
             lambda _, message: progress(message), verify)


def prepare_all(progress: Callable[[int, str], None]):
    total = sum(size for _, size, _, _ in WEIGHTS.values())
    done = 0
    for name, (relative, size, digest, url) in WEIGHTS.items():
        download(ROOT / relative, size, digest, url, f"модель {name}",
                 lambda percent, msg: progress((done * 100 + size * percent) // total, msg))
        done += size
