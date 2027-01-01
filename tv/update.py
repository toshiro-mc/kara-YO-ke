"""Update an installed copy of Kara-YO-ke TV over an already authorized ADB connection."""

import argparse
import ipaddress
import os
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
APK = ROOT / "dist" / "Kara-YO-ke-TV-debug.apk"
PACKAGE = "app.karayoke.tv"


def find_adb():
    exe = "adb.exe" if os.name == "nt" else "adb"
    sdk_dirs = [os.getenv("ANDROID_HOME"), os.getenv("ANDROID_SDK_ROOT")]
    properties = ROOT / "tv" / "local.properties"
    if properties.is_file():
        for line in properties.read_text(encoding="utf-8-sig").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "sdk.dir":
                sdk_dirs.append(value.strip().replace("\\:", ":").replace("\\\\", "\\"))
    if os.getenv("LOCALAPPDATA"):
        sdk_dirs.append(Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk")
    for folder in filter(None, sdk_dirs):
        candidate = Path(folder) / "platform-tools" / exe
        if candidate.is_file():
            return candidate
    if found := shutil.which(exe):
        return Path(found)
    raise RuntimeError("Установите Android SDK Platform-Tools и укажите ANDROID_HOME или добавьте adb в PATH.")


def endpoint(value):
    host, _, port = value.partition(":")
    try:
        address = ipaddress.IPv4Address(host)
        if (address.is_private and not address.is_unspecified and not address.is_reserved
                and port.isascii() and port.isdecimal() and 0 < int(port) <= 65535):
            return f"{address}:{int(port)}"
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Нужны локальный IPv4 и порт с экрана ТВ, например 192.168.1.25:38015.")


def select_device(adb, serial=None):
    devices = [line.split()[0] for line in adb("devices").splitlines()
               if len(line.split()) >= 2 and line.split()[1] == "device"]
    if serial:
        if serial not in devices:
            raise RuntimeError("Нет подключения к выбранному ТВ. Проверьте адрес, порт и разрешение отладки.")
        devices = [serial]
    if not devices:
        raise RuntimeError("ТВ не подключён. Включите беспроводную отладку и укажите --pair или --connect. "
                           "См. docs/tv-client/update.md.")
    if len(devices) != 1:
        raise RuntimeError("Подключено несколько устройств. Укажите --device и идентификатор ТВ из --list.")
    device = devices[0]
    if not adb("-s", device, "shell", "pm", "path", PACKAGE).startswith("package:"):
        raise RuntimeError("На устройстве нет Kara-YO-ke TV. Автоматическая установка отменена.")
    return device


def main():
    parser = argparse.ArgumentParser(description="Обновление Kara-YO-ke TV по ADB с сохранением данных.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="показать устройства без установки")
    mode.add_argument("--pair", type=endpoint, metavar="IP:PORT", help="только привязать ADB по коду с ТВ")
    mode.add_argument("--connect", type=endpoint, metavar="IP:PORT", help="подключиться к ТВ и обновить")
    mode.add_argument("--device", metavar="SERIAL", help="выбрать уже подключённый ТВ из списка")
    args = parser.parse_args()
    exe = find_adb()

    def adb(*command):
        result = subprocess.run([exe, *command], capture_output=True, encoding="utf-8", errors="replace", timeout=120)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or result.stdout.strip() or "Ошибка ADB.")
        return result.stdout.strip()

    if args.list:
        print(adb("devices", "-l"))
        return 0
    if args.pair:
        # Keep the pairing code out of logs, process arguments and shell history.
        return subprocess.call([exe, "pair", args.pair])
    if not APK.is_file():
        raise RuntimeError("APK не найден. Сначала выполните tv\\build.cmd.")
    if args.connect:
        print(adb("connect", args.connect))
    serial = select_device(adb, args.connect or args.device)
    print(f"Обновление {PACKAGE} на {serial}…", flush=True)
    result = adb("-s", serial, "install", "-r", str(APK))
    if "Success" not in result.splitlines():
        raise RuntimeError(result or "Android не подтвердил установку.")
    print("Готово. Запустите Kara-YO-ke на телевизоре.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
