"""Install the private runtime and weights using only the Python standard library."""
import argparse
from functools import partial
from hashlib import sha256
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import time

from . import i18n, models, runtime

# Setup runs in its own process before the main window can change the language.
tr = partial(i18n.translate, language=i18n.load_language())
ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / ".tools"
READY = ROOT / ".venv/karaoke.ready"
PACKAGES = ROOT / "requirements.txt"
LAUNCHER = "Karaoke.command" if sys.platform == "darwin" else "Karaoke.cmd"
ROCM_INDEX = "https://stable.repo.amd.com/rocm/whl-next/"
ROCM_VERSION = "10.2.0"
ROCM_TORCH_VERSION = f"2.15.0+rocm{ROCM_VERSION}"
ROCM_TORCHAUDIO_VERSION = f"2.11.1+rocm{ROCM_VERSION}"
# Map discrete AMD PCI device IDs (VEN_1002) to supported Windows ROCm targets.
AMD_PCI_ARCHES = {
    "7550": "gfx1201",  # Radeon RX 9070 / RX 9070 XT / RX 9070 GRE / AI PRO R9700
    "7551": "gfx1201",  # Navi 48 variant
    "7590": "gfx1200",  # Radeon RX 9060 / RX 9060 XT
    "744C": "gfx1100",  # Radeon RX 7900 XTX / XT / GRE
    "7448": "gfx1100",  # Radeon PRO W7900
    "744A": "gfx1100",  # Radeon PRO W7800
    "747E": "gfx1101",  # Radeon RX 7800 XT / RX 7700 XT
    "7470": "gfx1101",  # Radeon PRO W7700
    "7480": "gfx1102",  # Radeon RX 7600 / RX 7600 XT / RX 7600M / RX 7700S
    "7483": "gfx1102",  # Radeon RX 7600 / PRO W7600
}
ROCM_ARCHES = tuple(dict.fromkeys(AMD_PCI_ARCHES.values()))
_AMD_PCI_DEVICE = re.compile(r"VEN_1002&DEV_([0-9A-F]{4})", re.I)


def rocm_arch(variant):
    if isinstance(variant, str) and variant.startswith("rocm-"):
        arch = variant.removeprefix("rocm-")
        if arch in ROCM_ARCHES:
            return arch
    return None


def known_windows_variant(variant):
    return variant in ("cpu", "cu126") or rocm_arch(variant) is not None


def saved_state():
    """Read the last successful setup, including the selected ROCm architecture."""
    try:
        previous = json.loads(READY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return previous if isinstance(previous, dict) else {}


def detect_amd_rocm_arch():
    if os.name != "nt":
        return None
    import winreg

    key_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as adapters:
            count = winreg.QueryInfoKey(adapters)[0]
            for index in range(count):
                subkey_name = winreg.EnumKey(adapters, index)
                if not subkey_name.isdigit():
                    continue
                try:
                    with winreg.OpenKey(adapters, subkey_name) as adapter:
                        device_id, _ = winreg.QueryValueEx(adapter, "MatchingDeviceId")
                except OSError:
                    continue
                match = _AMD_PCI_DEVICE.search(str(device_id))
                if match:
                    arch = AMD_PCI_ARCHES.get(match.group(1).upper())
                    if arch:
                        return arch
    except OSError:
        return None
    return None


def variant_for_machine():
    if sys.platform == "darwin":
        if platform.machine() != "arm64":
            raise RuntimeError("Kara-YO-ke requires an Apple Silicon Mac (arm64).")
        return "macos-arm64"
    for key, relative in (("SystemRoot", "System32/nvidia-smi.exe"),
                          ("ProgramFiles", "NVIDIA Corporation/NVSMI/nvidia-smi.exe")):
        if key in os.environ and (Path(os.environ[key]) / relative).is_file():
            return "cu126"
    arch = detect_amd_rocm_arch()
    if arch:
        return f"rocm-{arch}"
    return "cpu"


def installed(name, version):
    try:
        return metadata.version(name) == version
    except metadata.PackageNotFoundError:
        return False


def packages_ready(variant):
    for line in PACKAGES.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#") and not installed(*line.split("==")):
            return False
    arch = rocm_arch(variant)
    if arch:
        expected = {
            "torch": ROCM_TORCH_VERSION,
            "torchaudio": ROCM_TORCHAUDIO_VERSION,
            f"amd-torch-device-{arch}": ROCM_TORCH_VERSION,
            "rocm": ROCM_VERSION,
            "rocm-sdk-core": ROCM_VERSION,
            "rocm-sdk-libraries": ROCM_VERSION,
            f"rocm-sdk-device-{arch}": ROCM_VERSION,
        }
        return all(installed(name, version) for name, version in expected.items())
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
    READY.unlink(missing_ok=True)
    (TOOLS / "setup.log").write_text("", encoding="utf-8")
    binary = "uv" if variant == "macos-arm64" else "uv.exe"
    uv = [TOOLS / "bin" / binary, "--no-config", "--cache-dir", TOOLS / "cache"]
    python = sys.executable
    arch = rocm_arch(variant)
    if arch:
        end = 39
    else:
        packages = runtime.PACKAGES[variant]
        size = sum(pkg.size for pkg in packages)
        model_size = sum(weight[1] for weight in models.WEIGHTS.values())
        end = round(90 * size / (size + model_size))
    if repair or not packages_ready(variant):
        if arch:
            base = [*uv, "pip", "install", "--no-progress", "--python", python,
                    "--default-index", "https://pypi.org/simple", "-r", PACKAGES, "pip"]
            if repair:
                base.append("--reinstall")
            run_step(base, report, 5, "Устанавливаю библиотеки и FFmpeg")
            # Install ROCm wheels via pip because uv rejects '+' in amdclang++ console_scripts.
            rocm_cmd = [
                python, "-m", "pip", "install", "--no-input",
                "--cache-dir", str(TOOLS / "cache/pip"),
                "--extra-index-url", ROCM_INDEX,
                "-c", str(PACKAGES),
                f"torch[device-{arch}]=={ROCM_TORCH_VERSION}",
                f"torchaudio=={ROCM_TORCHAUDIO_VERSION}",
            ]
            if repair:
                rocm_cmd.append("--force-reinstall")
            run_step(rocm_cmd, report, end, "Устанавливаю PyTorch с поддержкой AMD ROCm")
        else:
            wheels = []
            done = 0
            for pkg in packages:
                # Adding desktop dependencies should not re-download PyTorch.
                if repair or not installed(pkg.name, pkg.version):
                    wheel = TOOLS / pkg.filename
                    models.download(wheel, pkg.size, pkg.sha256, pkg.url, pkg.name,
                                    lambda p, msg: report(end * (done + pkg.size * p // 100) // size, msg))
                    wheels.append(wheel)
                done += pkg.size
            command = [*uv, "pip", "install", "--no-progress", "--python", python,
                       "--default-index", "https://pypi.org/simple", "-r", PACKAGES, *wheels]
            if repair:
                command.append("--reinstall")
            run_step(command, report, end, "Устанавливаю библиотеки и FFmpeg")
            for wheel in wheels:
                wheel.unlink(missing_ok=True)
    run_step([*uv, "pip", "check", "--python", python], report, end + 6,
             "Проверяю совместимость библиотек")
    run_step([python, "-m", "karaoke.install", "--test-runtime"], report, end + 7,
             "Проверяю запуск PyTorch, интерфейса и FFmpeg")
    start = end + 9
    models.prepare_all(lambda p, msg: report(start + (99 - start) * p // 100, msg))
    current = state(variant)
    if current is None or not packages_ready(variant):
        raise RuntimeError(tr("Установка неполная. Повторите запуск {}.").format(LAUNCHER))
    READY.write_text(json.dumps(current), encoding="utf-8")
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
    required = [b"ass", b"amix", b"alimiter"]
    required += [b"atempo", b"asetrate", b"aresample"] if sys.platform == "darwin" else [b"rubberband"]
    for name in required:
        if name not in filters:
            raise RuntimeError(f"FFmpeg: {name.decode()} filter missing")
    # Verify the native operator used for MMS timing without loading weights.
    torchaudio.functional.forced_align(torch.zeros(1, 3, 2), torch.tensor([[1]], dtype=torch.int32))
    print(torch.__version__, torchaudio.__version__, "MPS:", torch.backends.mps.is_available(),
          "HIP:", torch.version.hip, "CUDA/HIP available:", torch.cuda.is_available())
    if torch.cuda.is_available():
        print("Devices:", [torch.cuda.get_device_name(i) for i in range(torch.cuda.device_count())])
    elif torch.version.hip:
        print(tr("ROCm не видит видеокарту. Проверьте драйвер AMD или запустите Karaoke.cmd --cpu."))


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
        parser.error("--rocm requires Windows")
    if Path(sys.prefix).resolve() != (ROOT / ".venv").resolve():
        raise RuntimeError(tr("Запустите установку через {}.").format(LAUNCHER))
    previous = saved_state()
    saved = previous.get("variant")
    if args.rocm:
        arch = detect_amd_rocm_arch()
        if arch is None:
            raise RuntimeError(tr("Не найдена поддерживаемая видеокарта AMD Radeon для ROCm. "
                                  "Запустите Karaoke.cmd --cpu или проверьте драйвер AMD."))
        variant = f"rocm-{arch}"
    elif sys.platform == "darwin":
        # Mac CPU and MPS share the same wheels. The launcher sets KARAOKE_CPU per session.
        variant = variant_for_machine()
    elif args.cpu:
        variant = "cpu"
    elif not args.repair and known_windows_variant(saved):
        variant = saved
    else:
        variant = variant_for_machine()
    if not args.repair and saved == variant and previous == state(variant) and packages_ready(variant):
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
