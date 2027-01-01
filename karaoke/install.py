"""Windows setup after bootstrapping Python. Only the standard library is needed."""
import argparse
from functools import partial
from hashlib import sha256
from importlib import metadata
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from . import i18n, models

# Setup runs in its own process before the main window can change the language.
tr = partial(i18n.translate, language=i18n.load_language())
ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / ".tools"
READY = ROOT / ".venv/karaoke.ready"
PACKAGES = ROOT / "requirements.txt"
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
WHEELS = {
    "cu126": {
        "torch": (2915474854, "cfb2c640a8955fbd8686c056802f53a512b610c098960d6dad5800cbc16c02b6"),
        "torchaudio": (4242362, "48e19338f6fd24588cd5608b21087d00b80e30ddf054d9ce83f792a4b0025d7f"),
    },
    "cpu": {
        "torch": (619392861, "7631ef49fbd38d382909525b83696dc12a55d68492ade4ace3883c62b9fc140f"),
        "torchaudio": (2501032, "db37df7eee906f8fe0a639fdc673f3541cb2e173169b16d4133447eb922d1938"),
    },
}


def rocm_arch(variant):
    if isinstance(variant, str) and variant.startswith("rocm-"):
        arch = variant.removeprefix("rocm-")
        if arch in ROCM_ARCHES:
            return arch
    return None


def known_variant(variant):
    return isinstance(variant, str) and (variant in WHEELS or rocm_arch(variant) is not None)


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
    return all(installed(name, f"2.8.0+{variant}") for name in WHEELS[variant])


def state(variant):
    """Stat the verified files at startup. Hash gigabytes only when they change."""
    stamp = sha256()
    for path in (PACKAGES, Path(__file__), ROOT / "karaoke/models.py", ROOT / "setup.ps1"):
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
    uv = [TOOLS / "bin/uv.exe", "--no-config", "--cache-dir", TOOLS / "cache"]
    python = sys.executable
    arch = rocm_arch(variant)
    end = 39 if variant == "cu126" or arch else 14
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
            for name, (size, digest) in WHEELS[variant].items():
                if not repair and installed(name, f"2.8.0+{variant}"):
                    continue  # Adding desktop dependencies should not re-download PyTorch.
                wheel = TOOLS / f"{name}-2.8.0+{variant}-cp311-cp311-win_amd64.whl"
                url = f"https://download.pytorch.org/whl/{variant}/" + wheel.name.replace("+", "%2B")
                start, span = (0, end - 1) if name == "torch" else (end - 1, 1)
                models.download(wheel, size, digest, url, name,
                                lambda p, msg: report(start + span * p // 100, msg))
                wheels.append(wheel)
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
        raise RuntimeError(tr("Установка неполная. Повторите запуск Karaoke.cmd."))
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
    backend = f"ROCm {torch.version.hip}" if torch.version.hip else "CUDA"
    device = torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CPU"
    print(torch.__version__, torchaudio.__version__, f"{backend}:", torch.cuda.is_available(), device)


def console_progress(percent, message):
    bar = "#" * (percent // 4)
    print(f"\r[{bar:25}] {percent:3}%  {tr(message):<60}", end="", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cpu", action="store_true")
    parser.add_argument("--repair", action="store_true")
    parser.add_argument("--no-gui", action="store_true")
    parser.add_argument("--test-runtime", action="store_true")
    args = parser.parse_args()
    if args.test_runtime:
        test_runtime()
        return
    if Path(sys.prefix).resolve() != ROOT / ".venv":
        raise RuntimeError(tr("Запустите установку через Karaoke.cmd."))
    try:
        previous = json.loads(READY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = None
    variant = "cpu" if args.cpu else variant_for_machine()
    if not args.repair and isinstance(previous, dict):
        if not args.cpu and known_variant(previous.get("variant")):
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
        retry = tr("После устранения ошибки снова запустите Karaoke.cmd.")
        sys.exit(f"\n{tr(str(exc))}\n{retry}")
