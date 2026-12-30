"""Install the local runtime and weights after bootstrapping Python."""
import argparse
from functools import partial
from hashlib import sha256
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time

from . import i18n, models, runtime

# Setup runs in its own process before the main window can change the language.
tr = partial(i18n.translate, language=i18n.load_language())
ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / ".tools"
PACKAGES = ROOT / "requirements.txt"
LAUNCHER = "Karaoke.command" if sys.platform == "darwin" else "Karaoke.cmd"
# PyTorch on Python 3.12 also requires setuptools at runtime.
ROCM_SETUPTOOLS = "84.2.1"


def environment(variant):
    return ROOT / (".venv-rocm" if variant == "rocm" else ".venv")


def variant_for_machine():
    if sys.platform == "darwin":
        if platform.machine() != "arm64":
            raise RuntimeError("Kara-YO-ke requires an Apple Silicon Mac (arm64).")
        return "macos-arm64"
    for key, relative in (("SystemRoot", "System32/nvidia-smi.exe"),
                          ("ProgramFiles", "NVIDIA Corporation/NVSMI/nvidia-smi.exe")):
        if key in os.environ and (Path(os.environ[key]) / relative).is_file():
            return "cu126"
    return "cpu"


def installed(name, version):
    try:
        return metadata.version(name) == version
    except metadata.PackageNotFoundError:
        return False


def packages_ready(variant):
    if variant == "rocm" and not installed("setuptools", ROCM_SETUPTOOLS):
        return False
    for line in PACKAGES.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#") and not installed(*line.split("==")):
            return False
    return all(installed(pkg.name, pkg.version) for pkg in runtime.PACKAGES[variant])


def state(variant):
    """Stat the verified files at startup. Hash gigabytes only when they change."""
    stamp = sha256()
    script = "Karaoke.command" if variant == "macos-arm64" else "setup.ps1"
    for path in (PACKAGES, Path(__file__), Path(runtime.__file__), ROOT / "karaoke/models.py", ROOT / script):
        stamp.update(path.read_bytes())
    times = {}
    for key, (relative, size, _, _) in models.WEIGHTS.items():
        path = models.ROOT / relative
        if not path.is_file() or path.stat().st_size != size:
            return None
        times[key] = path.stat().st_mtime_ns
    return {"root": str(ROOT), "version": stamp.hexdigest(), "variant": variant, "models": times}


def run_step(command, report, percent, title):
    log = TOOLS / "setup.log"
    title = tr(title)
    report(percent, title)
    with log.open("ab") as stream:
        with subprocess.Popen(command, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT) as proc:
            try:
                started = time.monotonic()
                while proc.poll() is None:
                    time.sleep(0.5)
                    elapsed = tr("{} с").format(int(time.monotonic() - started))
                    report(percent, f"{title} · {elapsed}")
            except KeyboardInterrupt:
                proc.terminate()
                raise
    if proc.returncode:
        reason = log.read_text(encoding="utf-8", errors="replace").strip()[-700:]
        details = tr("Ошибка установки. Подробности в .tools/setup.log")
        raise RuntimeError(f"{title}\n{details}\n{reason}")


def install(variant, repair, report):
    ready = environment(variant) / "karaoke.ready"
    ready.unlink(missing_ok=True)
    (TOOLS / "setup.log").write_text("", encoding="utf-8")
    binary = "uv" if variant == "macos-arm64" else "uv.exe"
    uv = [TOOLS / "bin" / binary, "--no-config", "--cache-dir", TOOLS / "cache"]
    python = sys.executable
    packages = runtime.PACKAGES[variant]
    size = sum(pkg.size for pkg in packages)
    model_size = sum(weight[1] for weight in models.WEIGHTS.values())
    end = round(90 * size / (size + model_size))
    if repair or not packages_ready(variant):
        archives = []
        done = 0
        for pkg in packages:
            path = TOOLS / pkg.filename
            models.download(path, pkg.size, pkg.sha256, pkg.url, pkg.name,
                            lambda p, msg: report(end * (done + pkg.size * p // 100) // size, msg))
            archives.append(path)
            done += pkg.size
        command = [*uv, "pip", "install", "--no-progress", "--python", python,
                   "--default-index", "https://pypi.org/simple", "-r", PACKAGES, *archives]
        if variant == "rocm":
            command.append(f"setuptools=={ROCM_SETUPTOOLS}")
        if repair:
            command.append("--reinstall")
        run_step(command, report, end, "Устанавливаю библиотеки и FFmpeg")
        for path in archives:
            path.unlink(missing_ok=True)
    run_step([*uv, "pip", "check", "--python", python], report, end + 6,
             "Проверяю совместимость библиотек")
    run_step([python, "-m", "karaoke.install", "--test-runtime"], report, end + 7,
             "Проверяю запуск PyTorch, интерфейса и FFmpeg")
    start = end + 9
    models.prepare_all(lambda p, msg: report(start + (99 - start) * p // 100, msg))
    current = state(variant)
    if current is None or not packages_ready(variant):
        raise RuntimeError(tr("Установка неполная. Повторите запуск {}.").format(LAUNCHER))
    ready.write_text(json.dumps(current), encoding="utf-8")
    report(100, tr("Готово"))


def test_runtime():
    # A separate process sees packages installed after this interpreter started.
    import imageio_ffmpeg
    import num2words
    import PIL.Image
    import PySide6.QtWidgets
    import torch
    import torchaudio
    import uroman
    import whisper

    ffmpeg = Path(imageio_ffmpeg.get_ffmpeg_exe()).resolve()
    if not ffmpeg.is_relative_to(Path(sys.prefix).resolve()):
        raise RuntimeError(tr("Не найден локальный FFmpeg."))
    subprocess.run([ffmpeg, "-version"], check=True)
    filters = subprocess.check_output([ffmpeg, "-hide_banner", "-filters"]).split()
    required = [b"ass", b"atempo", b"asetrate", b"aresample"] if sys.platform == "darwin" else [b"ass", b"rubberband"]
    for name in required:
        if name not in filters:
            raise RuntimeError(f"FFmpeg: {name.decode()} filter missing")
    print(torch.__version__, torchaudio.__version__, "MPS:", torch.backends.mps.is_available(),
          "HIP:", torch.version.hip, "CUDA/HIP available:", torch.cuda.is_available())
    if torch.version.hip:
        # A missing GPU driver should not block playback, exports or CPU conversion.
        if not torch.cuda.is_available():
            print(tr("ROCm не видит видеокарту. Проверьте драйвер AMD или запустите Karaoke.cmd --cpu."))
        print("ROCm devices:", [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())])
        torchaudio.functional.forced_align(torch.zeros(1, 3, 2), torch.tensor([[1]], dtype=torch.int32))


def console_progress(percent, message):
    bar = "#" * (percent // 4)
    print(f"\r[{bar:25}] {percent:3}%  {tr(message):<60}", end="", flush=True)


def main():
    parser = argparse.ArgumentParser()
    backend = parser.add_mutually_exclusive_group()
    backend.add_argument("--cpu", action="store_true")
    backend.add_argument("--rocm", action="store_true")
    parser.add_argument("--repair", action="store_true")
    parser.add_argument("--no-gui", action="store_true")
    parser.add_argument("--test-runtime", action="store_true")
    args = parser.parse_args()
    if args.test_runtime:
        test_runtime()
        return
    if args.rocm and sys.platform != "win32":
        parser.error("--rocm requires Windows 11 x64")
    variant = "rocm" if args.rocm else variant_for_machine()
    if args.cpu and variant != "macos-arm64":
        variant = "cpu"
    folder = environment(variant)
    if Path(sys.prefix).resolve() != folder.resolve():
        raise RuntimeError(tr("Запустите установку через {}.").format(LAUNCHER))
    try:
        previous = json.loads((folder / "karaoke.ready").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = None
    if not args.repair and isinstance(previous, dict):
        if not args.cpu and variant in ("cpu", "cu126") and previous.get("variant") in ("cpu", "cu126"):
            variant = previous["variant"]
        if previous == state(variant) and packages_ready(variant):
            if args.no_gui:
                print(f"{tr('Готово')} · {variant}")
            return

    print(tr("[3/3] Модели и библиотеки"))
    print(tr("MMS можно использовать только в некоммерческих целях."), "(THIRD_PARTY.md)", flush=True)
    if args.no_gui:
        install(variant, args.repair, console_progress)
        print()
    else:
        from .setup_ui import run
        run(lambda report: install(variant, args.repair, report), variant)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(tr("Установка отменена."))
    except Exception as exc:
        retry = tr("После устранения ошибки снова запустите {}.").format(LAUNCHER)
        sys.exit(f"\n{tr(str(exc))}\n{retry}")
