import argparse
import json
import os
from pathlib import Path
import sys

from . import APP_NAME


def _cancelled():
    # A blocking read of stdin from a helper thread can deadlock DLL loading
    # on Windows. Only read the GUI pipe when there is data to consume.
    if sys.stdin is None:
        return False
    try:
        fd = sys.stdin.fileno()
        if os.name == "nt":
            import _winapi
            import msvcrt
            available, _ = _winapi.PeekNamedPipe(msvcrt.get_osfhandle(fd), 0)
        else:
            import select
            available = select.select([fd], [], [], 0)[0]
        return bool(available and b"cancel" in os.read(fd, 1024))
    except OSError:
        return False


def parser():
    cli = argparse.ArgumentParser(prog="python -m karaoke", description=f"{APP_NAME} · локальный конвертер")
    sub = cli.add_subparsers(dest="action")
    sub.add_parser("gui", help="Открыть окно")
    setup = sub.add_parser("setup", help="Загрузить и проверить модели")
    setup.add_argument("--json-progress", action="store_true")
    convert = sub.add_parser("convert", help="Создать караоке из аудиозаписи")
    convert.add_argument("source", type=Path)
    convert.add_argument("--model", default="turbo", choices=("turbo", "small"))
    convert.add_argument("--language", default="auto")
    convert.add_argument("--lyrics", type=Path)
    convert.add_argument("--include-vocals", action="store_true", help="Добавить оригинал в KYO")
    render = sub.add_parser("render", help="Собрать караоке из сохранённого проекта")
    render.add_argument("project", type=Path)
    render.add_argument("--default-background", action="store_true")
    render.add_argument("--original", type=Path, help="Оригинальная запись для добавления в KYO")
    for cmd in (convert, render):
        cmd.add_argument("--format", choices=("mp4", "kyo"), default="mp4", help="Формат караоке")
        cmd.add_argument("--label-language", choices=("ru", "en"), help="Язык надписей")
        cmd.add_argument("--image", action="append", type=Path, help="Одна папка или по одному файлу на параметр")
        cmd.add_argument("--output-dir", type=Path)
        cmd.add_argument("--json-progress", action="store_true")
    return cli


def main():
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    args = parser().parse_args()
    if args.action in (None, "gui"):
        from .gui import main as gui
        return gui()

    machine = getattr(args, "json_progress", False)
    last = None

    def emit(**event):
        if machine:
            print(json.dumps(event, ensure_ascii=False), flush=True)
        else:
            print(*event.values(), flush=True)

    def update(percent, message):
        nonlocal last
        if machine and _cancelled():
            raise KeyboardInterrupt
        if (percent, message) != last:
            emit(progress=percent, message=message)
            last = (percent, message)

    try:
        if args.action == "setup":
            from .models import prepare_all
            prepare_all(update)
            update(100, "Модели готовы")
            return 0
        from .pipeline import convert, rerender
        if args.action == "convert":
            result = convert(args.source, args.output_dir or args.source.parent, args.lyrics,
                             args.image or [], args.language, args.model, update,
                             label_language=args.label_language, output_format=args.format,
                             include_vocals=args.include_vocals)
        else:
            result = rerender(args.project, args.output_dir,
                              [] if args.default_background else args.image, update,
                              label_language=args.label_language, output_format=args.format, original=args.original)
        emit(progress=100, message="Караоке готово" if args.format == "kyo" else "Видео готово")
        emit(result=str(result))
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        emit(error=str(exc) or type(exc).__name__)
        return 1


if __name__ == "__main__":
    sys.exit(main())
