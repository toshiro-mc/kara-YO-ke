import argparse
import json
import os
from pathlib import Path
import re
import sys
import threading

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


def _metadata_values(data) -> dict[str, str]:
    from .audio import METADATA_FFMPEG_KEYS

    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("Поле metadata в очереди должно быть объектом JSON.")
    values = {}
    for key, value in data.items():
        name = key.strip().lower()
        if name not in METADATA_FFMPEG_KEYS:
            raise ValueError(f"Неизвестное поле метаданных «{key}».")
        if isinstance(value, (list, dict)):
            raise ValueError(f"Поле метаданных «{key}» должно содержать одно значение.")
        if value is not None:
            values[name] = str(value).strip()
    return values


def _batch_metadata_fields(spec) -> tuple[str, ...]:
    from .audio import parse_metadata_fields

    if spec is not None and not isinstance(spec, (str, list)):
        raise ValueError("Поле metadata_fields в очереди должно быть строкой или массивом имён полей.")
    return parse_metadata_fields(spec)


def _batch_images(paths) -> list[Path]:
    if paths is None:
        return []
    if not isinstance(paths, list) or not all(isinstance(p, str) and p.strip() for p in paths):
        raise ValueError("Поле images в очереди должно быть массивом путей.")
    return [Path(p) for p in paths]


def _parse_metadata_overrides(entries: list[str] | None) -> dict[str, str]:
    overrides: dict[str, str] = {}
    for entry in entries or ():
        key, sep, value = entry.partition("=")
        if not sep or not key.strip():
            raise ValueError(f"Ожидается формат --metadata ключ=значение, получено «{entry}».")
        overrides[key.strip().lower()] = value.strip()
    return _metadata_values(overrides)


def _resolve_vocal_option(spec, output_format: str) -> tuple[bool, tuple[float, ...]]:
    """Map CLI/manifest include_vocals to (include_in_kyo, mp4_vocal_tracks_db)."""
    from .audio import parse_vocal_tracks

    if spec is None or spec is False:
        return False, ()
    if spec is True:
        return True, (0.0,) if output_format == "mp4" else ()
    tracks = parse_vocal_tracks(spec)
    return bool(tracks), tracks


def _normalize_argv(argv: list[str]) -> list[str]:
    """Allow leading-hyphen values like `--poster-suffix -poster` or `--include-vocals -7.5;0`."""
    out: list[str] = []
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--":
            return out + argv[idx:]
        if arg in ("--poster-suffix", "--include-vocals") and idx + 1 < len(argv):
            nxt = argv[idx + 1]
            if arg == "--include-vocals":
                # Bind only level lists and explicit "off" values. Otherwise
                # nargs="?" would eat a positional like "01.mp3" or ".".
                value = nxt.strip().lower()
                if value in ("none", "off", "false") or re.fullmatch(r"[+-]?\.?\d[\d.+,;\se-]*", value):
                    out.append(f"{arg}={nxt}")
                    idx += 2
                    continue
                if not nxt.startswith("-"):
                    out.extend((nxt, arg))
                    idx += 2
                    continue
            # Keep long options (including --option=value) and -h for argparse.
            elif nxt.startswith("-") and not nxt.startswith("--") and nxt != "-h":
                out.append(f"{arg}={nxt}")
                idx += 2
                continue
        out.append(arg)
        idx += 1
    return out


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
    convert.add_argument("--include-vocals", nargs="?", const=True, default=None,
                         help="Добавить вокал: оригинал в KYO и/или доп. дорожки в MP4 в дБ (напр. -7.5;0)")
    convert.add_argument("--background-mode", choices=("default", "cover"), default="default",
                         help="В режиме cover обложка трека имеет приоритет над --image и стандартным фоном")
    render = sub.add_parser("render", help="Собрать караоке из сохранённого проекта")
    render.add_argument("project", type=Path)
    render.add_argument("--default-background", action="store_true")
    render.add_argument("--original", type=Path, help="Оригинальная запись для добавления в KYO или MP4")
    render.add_argument("--include-vocals", nargs="?", const=True, default=None,
                        help="Оригинал в KYO или вокальные дорожки в MP4 в дБ (напр. -7.5;0). Нужен --original")
    batch = sub.add_parser("batch", help="Обработать очередь песен")
    batch.add_argument("manifest", type=Path)
    batch.add_argument("--staging-dir", type=Path,
                       help="Промежуточная папка на быстром диске для асинхронного переноса")
    batch.add_argument("--poster-suffix", default=None,
                       help="Сохранить первый кадр MP4 как JPEG-постер с этим суффиксом (например, -poster)")
    batch.add_argument("--metadata-fields", default=None,
                       help="Поля метаданных MP4 через запятую (по умолчанию: title,artist,year,album; none — отключить)")
    batch.add_argument("--background-mode", choices=("default", "cover"), default=None,
                       help="Режим фона: default (аврора или images) или cover (обложка трека с фолбеком на images/аврору)")
    batch.add_argument("--image", action="append", type=Path,
                       help="Фон по умолчанию (или фолбек для --background-mode cover), если у элемента не заданы images")
    batch.add_argument("--include-vocals", nargs="?", const=True, default=None,
                       help="Вокал по умолчанию для очереди: флаг для KYO или уровни в дБ для MP4 (напр. -7.5;0)")
    batch.add_argument("--json-progress", action="store_true")
    for cmd in (convert, render):
        cmd.add_argument("--format", choices=("mp4", "kyo"), default="mp4", help="Формат караоке")
        cmd.add_argument("--label-language", choices=("ru", "en"), help="Язык надписей")
        cmd.add_argument("--image", action="append", type=Path, help="Одна папка или по одному файлу на параметр")
        cmd.add_argument("--output-dir", type=Path)
        cmd.add_argument("--poster-suffix", default=None,
                         help="Сохранить первый кадр MP4 как JPEG-постер с этим суффиксом (например, -poster)")
        cmd.add_argument("--metadata-fields", default=None,
                         help="Поля метаданных MP4 через запятую (по умолчанию: title,artist,year,album; none — отключить)")
        cmd.add_argument("--metadata", action="append", default=None,
                         help="Явное поле метаданных в формате ключ=значение (можно указывать несколько раз)")
        cmd.add_argument("--json-progress", action="store_true")
    return cli


def main():
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    args = parser().parse_args(_normalize_argv(sys.argv[1:]))
    if args.action in (None, "gui"):
        from .gui import main as gui
        return gui()

    machine = getattr(args, "json_progress", False)
    last = None
    cancel_lock = threading.Lock()
    cancelled_flag = False

    def is_cancelled():
        nonlocal cancelled_flag
        if not machine:
            return False
        with cancel_lock:
            if not cancelled_flag and _cancelled():
                cancelled_flag = True
            return cancelled_flag

    def emit(**event):
        if machine:
            print(json.dumps(event, ensure_ascii=False), flush=True)
        else:
            print(*event.values(), flush=True)

    def update(percent, message):
        nonlocal last
        if is_cancelled():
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
        from .pipeline import BatchItem, convert, convert_batch, rerender
        if args.action == "batch":
            from .audio import parse_vocal_tracks

            manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
            raw_items = manifest.get("items") if isinstance(manifest, dict) else None
            if not isinstance(raw_items, list) or not raw_items:
                raise ValueError("В списке items должна быть хотя бы одна песня.")
            if not all(isinstance(entry, dict) for entry in raw_items):
                raise ValueError("Каждая песня в списке items должна быть объектом JSON.")
            staging_dir = args.staging_dir or (
                Path(manifest["staging_dir"]) if manifest.get("staging_dir") else None
            )
            # CLI options replace manifest defaults. An explicit per-song value
            # takes precedence, including an empty suffix or an empty image list.
            default_poster_suffix = (
                args.poster_suffix if args.poster_suffix is not None
                else manifest.get("poster_suffix")
            )
            default_metadata_fields = _batch_metadata_fields(
                args.metadata_fields if args.metadata_fields is not None else manifest.get("metadata_fields")
            )
            vocal_defaults = manifest if args.include_vocals is None else {"include_vocals": args.include_vocals}
            default_metadata = _metadata_values(manifest.get("metadata"))
            default_background_mode = args.background_mode or manifest.get("background_mode", "default")
            default_images = args.image or _batch_images(manifest.get("images"))
            indices = [int(entry.get("index", idx)) for idx, entry in enumerate(raw_items)]
            items = []
            for entry in raw_items:
                item_meta = _metadata_values(entry.get("metadata"))
                # Both names write the same MP4 date tag. The song wins even
                # if it uses a different spelling from the manifest default.
                defaults = default_metadata.copy()
                if "year" in item_meta or "date" in item_meta:
                    defaults.pop("year", None)
                    defaults.pop("date", None)
                item_fmt = entry.get("format", "mp4")
                extra_outputs = tuple(
                    (extra["format"], Path(extra["output_dir"]))
                    for extra in entry.get("extra_outputs") or []
                )
                has_mp4 = item_fmt == "mp4" or any(fmt == "mp4" for fmt, _ in extra_outputs)
                raw_vocals = entry.get("include_vocals", vocal_defaults.get("include_vocals"))
                inc_vocals, voc_tracks = _resolve_vocal_option(raw_vocals, "mp4" if has_mp4 else item_fmt)
                # A song's include_vocals replaces the entire default. Its
                # separate vocal_tracks, if present, only overrides MP4.
                settings = entry if "include_vocals" in entry or "vocal_tracks" in entry else vocal_defaults
                if "vocal_tracks" in settings:
                    voc_tracks = parse_vocal_tracks(settings["vocal_tracks"])
                    if raw_vocals is None:
                        inc_vocals = bool(voc_tracks)
                items.append(BatchItem(
                    source=Path(entry["source"]),
                    output=Path(entry["output_dir"]),
                    lyrics=Path(entry["lyrics"]) if entry.get("lyrics") else None,
                    images=_batch_images(entry["images"]) if "images" in entry else list(default_images),
                    language=entry.get("language", "auto"),
                    model=entry.get("model", "turbo"),
                    label_language=entry.get("label_language"),
                    output_format=item_fmt,
                    include_vocals=inc_vocals,
                    extra_outputs=extra_outputs,
                    poster_suffix=entry.get("poster_suffix", default_poster_suffix),
                    metadata_fields=(
                        _batch_metadata_fields(entry["metadata_fields"])
                        if "metadata_fields" in entry else default_metadata_fields
                    ),
                    metadata=(defaults | item_meta) or None,
                    background_mode=entry.get("background_mode", default_background_mode),
                    vocal_tracks=voc_tracks,
                ))
            last_per_item: dict[int, tuple[int, str]] = {}

            def batch_progress(pos, percent, message):
                key = (percent, message)
                if last_per_item.get(pos) != key:
                    last_per_item[pos] = key
                    emit(index=indices[pos], progress=percent, message=message)

            def batch_done(pos, result, error):
                row = indices[pos]
                if result is not None:
                    fmt = items[pos].output_format
                    emit(index=row, progress=100, message="Караоке готово" if fmt == "kyo" else "Видео готово")
                    emit(index=row, result=str(result))
                else:
                    emit(index=row, error=error)

            results = convert_batch(
                items, batch_progress, batch_done,
                is_cancelled=is_cancelled, staging_dir=staging_dir,
            )
            emit(batch_done=True)
            return 1 if any(path is None for path, _ in results) else 0
        metadata_overrides = _parse_metadata_overrides(args.metadata)
        inc_vocals, voc_tracks = _resolve_vocal_option(args.include_vocals, args.format)
        if args.action == "convert":
            result = convert(args.source, args.output_dir or args.source.parent, args.lyrics,
                             args.image or [], args.language, args.model, update,
                             label_language=args.label_language, output_format=args.format,
                             include_vocals=inc_vocals,
                             poster_suffix=args.poster_suffix,
                             metadata_fields=args.metadata_fields,
                             metadata_overrides=metadata_overrides,
                             background_mode=args.background_mode,
                             vocal_tracks=voc_tracks)
        else:
            if args.format == "kyo" and args.include_vocals is not None:
                if inc_vocals and args.original is None:
                    raise ValueError("Для добавления вокала в KYO укажите --original.")
                if not inc_vocals:
                    args.original = None
            result = rerender(args.project, args.output_dir,
                              [] if args.default_background else args.image, update,
                              label_language=args.label_language, output_format=args.format,
                              original=args.original, poster_suffix=args.poster_suffix,
                              metadata_fields=args.metadata_fields,
                              metadata_overrides=metadata_overrides,
                              vocal_tracks=voc_tracks)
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
