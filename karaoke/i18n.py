"""Desktop translations. The worker's JSON protocol and song language are independent."""

from functools import cache
import json
import locale
from pathlib import Path
import re
import subprocess
import sys

SETTINGS = Path(__file__).resolve().parents[1] / ".tools/settings.json"
TIMER_LABELS = {
    "en": ("Intro", "Instrumental break"),
    "ru": ("Вступление", "Проигрыш"),
}


@cache
def _mac_language():
    # Terminal's LANG often describes the region, even for a Russian desktop.
    try:
        languages = subprocess.check_output(
            ["/usr/bin/defaults", "read", "-g", "AppleLanguages"],
            stderr=subprocess.DEVNULL, text=True, timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"[a-zA-Z]+", languages)
    return match[0].lower() if match else None


def system_language() -> str:
    if sys.platform == "win32":
        # Use the Windows display language, independent of regional formats.
        from ctypes import windll
        lang_id = windll.kernel32.GetUserDefaultUILanguage()
        return "ru" if lang_id & 0x3ff == 0x19 else "en"  # PRIMARYLANGID, LANG_RUSSIAN
    if sys.platform == "darwin" and (language := _mac_language()):
        return "ru" if language == "ru" else "en"
    name = locale.getlocale()[0] or ""
    return "ru" if name.lower().replace("-", "_").split("_")[0] == "ru" else "en"


def load_settings() -> dict:
    try:
        data = json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    default = system_language()
    for key in ("ui_language", "label_language"):
        if data.get(key) not in ("ru", "en"):
            data[key] = default
    return data


def load_language() -> str:
    return load_settings()["ui_language"]


def load_label_language() -> str:
    return load_settings()["label_language"]


def save_settings(**changes) -> None:
    data = load_settings()
    data.update(changes)
    try:
        SETTINGS.parent.mkdir(exist_ok=True)
        temp = SETTINGS.with_suffix(".json.tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8")
        temp.replace(SETTINGS)
    except OSError:
        pass  # The selector still works for this session on a read-only install.


_EN = {
    "Первый запуск": "First launch",
    "Подготовка к работе": "Setting up Karaoke",
    "Процессор · CPU": "CPU",
    "Проверяю установку…": "Checking installation…",
    "MMS можно использовать только в некоммерческих целях.": "MMS is licensed for non-commercial use only.",
    "Условия использования · THIRD_PARTY.md": "License terms · THIRD_PARTY.md",
    "Отменяю установку… Жду завершения текущей операции.":
        "Cancelling setup… Waiting for the current step to finish.",
    "Не удалось подготовить караоке": "Karaoke setup failed",
    "Устанавливаю библиотеки и FFmpeg": "Installing packages and FFmpeg",
    "Устанавливаю PyTorch с поддержкой AMD ROCm": "Installing PyTorch with AMD ROCm support",
    "Проверяю совместимость библиотек": "Checking package compatibility",
    "Проверяю запуск PyTorch, интерфейса и FFmpeg": "Testing PyTorch, the interface and FFmpeg",
    "Установка неполная. Повторите запуск {}.": "Setup is incomplete. Run {} again.",
    "Не найден локальный FFmpeg.": "The local FFmpeg executable is missing.",
    "Запустите установку через {}.": "Start setup using {}.",
    "ROCm не видит видеокарту. Проверьте драйвер AMD или запустите Karaoke.cmd --cpu.":
        "ROCm cannot detect the GPU. Check the AMD driver or run Karaoke.cmd --cpu.",
    "Не найдена поддерживаемая видеокарта AMD Radeon для ROCm. Запустите Karaoke.cmd --cpu или проверьте драйвер AMD.":
        "No supported AMD Radeon GPU found for ROCm. Run Karaoke.cmd --cpu or check the AMD driver.",
    "[3/3] Модели и библиотеки": "[3/3] Models and packages",
    "Установка отменена.": "Setup cancelled.",
    "После устранения ошибки снова запустите {}.": "Fix the issue and run {} again.",
    "Ошибка установки. Подробности в .tools/setup.log": "Setup failed. See .tools/setup.log for details.",
    "{} с": "{} s",
    "Создать": "Create",
    "Библиотека": "Library",
    "Формат": "Format",
    "Видео · MP4": "Video · MP4",
    "Караоке · KYO": "Karaoke · KYO",
    "Минус, текст и фоны для плеера": "Backing track, lyrics and backgrounds for the player",
    "Видео для любого проигрывателя": "Video for a standard media player",
    "В библиотеку": "Add to library",
    "Играть": "Play",
    "Сохранить минус": "Save backing track",
    "Экспорт": "Export",
    "Что сохранить?": "What would you like to save?",
    "Только минус": "Backing track only",
    "Видео MP4": "MP4 video",
    "Сохранить видео": "Save video",
    "Не удалось сохранить видео": "Could not save video",
    "Экспорт отменён": "Export cancelled",
    "Неподдерживаемый формат видео.": "Unsupported video format.",
    "Выберите другое имя для копии видео.": "Choose a different name for the video copy.",
    "Вокал": "Vocals",
    "Уровень вокала": "Vocal level",
    "Громкость вокала от 0% до 100% с шагом 10%": "Vocal volume from 0% to 100% in 10% steps",
    "Вкл": "On",
    "Выкл": "Off",
    "Включить вокал": "Enable vocals",
    "Выключить вокал": "Mute vocals",
    "С вокалом": "Include vocals",
    "Сохранить оригинал для переключения между минусом и вокалом в плеере.":
        "Include the original recording so you can switch vocals on and off in the player.",
    "Выбрать папку с фотографиями": "Choose a background folder",
    "В папке нет поддерживаемых изображений.": "This folder contains no supported images.",
    "Выберите песни и фото или папку с фото. Для очереди положите одноимённые файлы LRC или TXT рядом с песнями.":
        "Select songs and photos or a photo folder. For a queue, place matching LRC or TXT files next to each song.",
    "Перетащите песни сюда": "Drop songs here",
    "Выбрать файлы": "Choose files",
    "Выберите песни": "Choose songs",
    "Добавить в очередь": "Add to queue",
    "Очередь · {}": "Queue · {}",
    "Запустить очередь": "Start queue",
    "Готово {} из {}": "Done {} of {}",
    "Ошибок {}": "Failed {}",
    "Обработка": "Converting",
    "Ошибка": "Failed",
    "В очереди": "Queued",
    "Действия": "More actions",
    "Удалить из библиотеки": "Remove from library",
    "Удалить песню из библиотеки?": "Remove this song from the library?",
    "Файл «{}» будет перемещён в корзину.": "The file “{}” will be moved to the Recycle Bin.",
    "В корзину": "Move to Recycle Bin",
    "Не удалось переместить файл в корзину.": "Could not move the file to the Recycle Bin.",
    "Файл изменился. Обновите список и попробуйте снова.": "The file changed. Refresh the list and try again.",
    "минус": "instrumental",
    "Сохраняю минус…": "Saving backing track…",
    "Минус сохранён": "Backing track saved",
    "Не удалось сохранить минус": "Could not save backing track",
    "Заменить файл «{}»?": "Replace “{}”?",
    "Неподдерживаемый формат минуса.": "Unsupported backing track format.",
    "В папке проекта не найден instrumental.wav.": "The project folder is missing instrumental.wav.",
    "Выберите другое имя для копии минуса.": "Choose a different name for the copy.",
    "Не удалось создать MP3.": "Could not encode MP3.",
    "Пауза": "Pause",
    "Пробел": "Space",
    "Перемотка": "Seek",
    "Скорость": "Speed",
    "Скорость без изменения тональности": "Change speed while preserving pitch",
    "Тональность": "Pitch",
    "Сдвиг в полутонах": "Pitch shift in semitones",
    "Сбросить настройки звука": "Reset audio settings",
    "Выйти": "Exit",
    "KYO  ·  Плеер  ·  60 кадров/с": "KYO  ·  Player  ·  60 fps",
    "Фон караоке": "Background",
    "Папка библиотеки": "Library folder",
    "Вернуть папку Library": "Restore default library folder",
    "Поиск по названию или исполнителю": "Search by title or artist",
    "Обновить список": "Refresh library",
    "Песен: {}": "Songs: {}",
    "Не удалось прочитать: {}": "Unreadable files: {}",
    "Папка библиотеки недоступна.": "The library folder is unavailable.",
    "Ничего не найдено": "No matching songs",
    "Здесь появятся ваши караоке.\nСоздайте песню в формате KYO или выберите папку с файлами .kyo.":
        "Your songs will appear here.\nCreate a KYO song or choose a folder containing .kyo files.",
    "Упаковываю караоке": "Packaging karaoke",
    "Караоке готово": "Karaoke ready",
    "Не удалось создать караоке": "Could not create karaoke",
    "Не удалось сжать фонограмму.": "Could not encode the backing track.",
    "Не удалось открыть файл караоке.": "Could not open the karaoke file.",
    "Превышен допустимый размер караоке.": "This song exceeds the karaoke file limits.",
    "Неизвестный формат караоке.": "Unknown karaoke format.",
    "Не удалось воспроизвести аудиодорожку.": "Could not play the audio track.",
    "Проверьте устройство вывода звука в Windows.": "Check the audio output device in Windows.",
    "Проверьте устройство вывода звука в macOS.": "Check the audio output device in macOS.",
    "Язык интерфейса": "Interface language",
    "Язык надписей": "Video label language",
    "Язык таймеров": "Timer label language",
    "Настройки": "Settings",
    "Выбрать песню": "Choose a song",
    "Выберите песню": "Choose a song",
    "Аудио": "Audio",
    "Перетащите песню сюда": "Drop a song here",
    "MP3, WAV, FLAC, M4A и другие форматы": "MP3, WAV, FLAC, M4A and more",
    "Выбрать файл": "Choose file",
    "Заменить файл": "Replace file",
    "Заменить {}": "Replace {}",
    "Текст песни": "Lyrics",
    "Добавить текст": "Add lyrics",
    "Текст вставлен": "Lyrics pasted",
    "Автоматическое распознавание": "Automatic transcription",
    "Фон видео": "Background",
    "Стандартный фон": "Default background",
    "Слайд-шоу из {} фото": "Slideshow · {} photos",
    "Выбрать фото": "Choose photos",
    "Папка для видео": "Output folder",
    "Рядом с песней": "Same folder as the song",
    "Сохранять рядом с песней": "Save in the song’s folder",
    "Изменить": "Edit",
    "Сменить папку": "Change",
    "MP4  ·  1920 × 1080  ·  30 кадров/с": "MP4  ·  1920 × 1080  ·  30 fps",
    "Создать караоке": "Create karaoke",
    "Открыть видео": "Open video",
    "Показать в папке": "Show in folder",
    "Отменить": "Cancel",
    "Выбор файлов": "File selection",
    "Можно выбрать одну песню, один TXT и несколько фото.":
        "Select one song, one TXT file and any number of photos.",
    "Вставьте текст целиком. Повторите припевы в порядке исполнения.":
        "Paste the full lyrics, including each repeated chorus in order.",
    "Оставьте поле пустым для автоматического распознавания.":
        "Leave blank to transcribe the song automatically.",
    "Текст (*.txt)": "Text (*.txt)",
    "Текст (*.txt *.lrc)": "Lyrics (*.txt *.lrc)",
    "Открыть TXT": "Open TXT",
    "Открыть TXT / LRC": "Open TXT / LRC",
    "Очистить": "Clear",
    "Готово": "Done",
    "Выберите фоны": "Choose background images",
    "Изображения": "Images",
    "Для смены порядка перетащите изображения.": "Drag images to reorder them.",
    "Добавить": "Add",
    "Убрать": "Remove",
    "Язык песни": "Song language",
    "Определить автоматически": "Detect automatically",
    "Русский": "Russian", "Английский": "English", "Испанский": "Spanish",
    "Итальянский": "Italian", "Немецкий": "German", "Французский": "French",
    "Украинский": "Ukrainian", "Португальский": "Portuguese", "Китайский": "Chinese",
    "Корейский": "Korean", "Японский": "Japanese", "Турецкий": "Turkish",
    "Распознавание слов": "Transcription",
    "Whisper Turbo · выше точность": "Whisper Turbo · higher accuracy",
    "Whisper Small · меньше памяти": "Whisper Small · less memory",
    "При добавленном тексте распознавание не требуется.":
        "Transcription is skipped when you supply lyrics.",
    "Песня обрабатывается на этом компьютере.\nПри первом запуске загружаются модели.":
        "Songs are processed on this computer.\nModels are downloaded on first launch.",
    "Не удалось открыть": "Could not open file or folder",
    "Не удалось сохранить текст": "Could not save lyrics",
    "Не удалось прочитать текст": "Could not read lyrics",
    "Не удалось создать видео": "Could not create video",
    "Код завершения {}": "Exit code {}",
    "Создание караоке": "Creating karaoke",
    "Остановить обработку и закрыть окно?": "Stop processing and close the window?",
    "Подготовка…": "Preparing…",
    "Проверяю файлы": "Checking files",
    "Подготавливаю модели": "Preparing models",
    "Отделяю вокал от музыки": "Separating vocals",
    "Распознаю слова": "Transcribing lyrics",
    "Сверяю слова с вокалом": "Aligning lyrics with vocals",
    "Создаю видео": "Rendering video",
    "Сохраняю файлы": "Saving files",
    "Остановка…": "Stopping…",
    "Создание отменено": "Cancelled",
    "Видео готово": "Video ready",
    "В текстовом файле нет слов песни.": "The text file contains no lyrics.",
    "Слишком много слов для этой записи. Проверьте текст и аудиофайл.":
        "Too many words for this recording. Check the lyrics and audio file.",
    "Разделите длинную запись и текст на отдельные песни.":
        "Split this recording and its lyrics into individual songs.",
    "В записи не обнаружен вокал.": "No vocals detected in this recording.",
    "Не удалось обнаружить вокал. Проверьте запись.": "No vocals detected. Check the recording.",
    "Не удалось распознать слова. Укажите язык или добавьте текст песни.":
        "Could not transcribe the song. Select the song language or add lyrics.",
    "Запись слишком короткая для песни.": "The recording is too short.",
    "Нет слов для отображения в видео.": "No lyrics to display in the video.",
    "Не найдено слов. Проверьте запись или добавьте текст песни.":
        "No lyrics found. Check the recording or add lyrics.",
    "При разделении дорожек получен некорректный звук.": "Vocal separation produced invalid audio.",
    "Модель MMS вернула некорректные оценки для синхронизации.": "MMS returned invalid alignment scores.",
    "Для разделения нужен непустой стереосигнал без повреждений.":
        "Vocal separation requires valid stereo audio.",
    "Сервер вернул неверный диапазон данных.": "The server returned an invalid byte range.",
    "Файл модели больше ожидаемого.": "The model file is larger than expected.",
    "Загрузка прервалась.": "Download interrupted.",
    "Контрольная сумма SHA-256 не совпадает.": "SHA-256 checksum mismatch.",
}

if sys.platform == "darwin":
    _EN.update({
        "Файл «{}» будет перемещён в корзину.": "The file “{}” will be moved to the Trash.",
        "В корзину": "Move to Trash",
        "Не удалось переместить файл в корзину.": "Could not move the file to the Trash.",
    })

# Match worker templates only. Never translate a filename or lyric inside one.
_ERRORS = {
    "Не удалось прочитать аудиодорожку «{}». Проверьте формат файла.":
        "Could not read audio from “{}”. Check the file format.",
    "Не удалось открыть изображение «{}».": "Could not open image “{}”.",
    "Не удалось прочитать изображение «{}»": "Could not read image “{}”.",
    "Не удалось записать видео. FFmpeg: {}": "Could not encode the video. FFmpeg: {}",
    "Проверьте время слова «{}» в проекте.": "Check the timing of “{}” in the project.",
    "Неизвестный язык надписей в проекте.": "Unknown video label language in the project.",
    "Вместо файла загрузки найдена ссылка: {}": "The download path is a symbolic link: {}",
}


def translate(message: str, language: str) -> str:
    if language == "ru":
        return message
    if message in _EN:
        return _EN[message]
    label, separator, device = message.rpartition(" · ")
    if separator and device in ("CPU", "MPS", "ROCm"):
        return _EN.get(label, label) + separator + device
    match = re.fullmatch(r"(Загружаю|Проверяю) (?:модель )?(.+?)(?: \(попытка (\d+/\d+)\))? · (\d+%)", message)
    if match:
        action, name, attempt, progress = match.groups()
        verb = "Downloading" if action == "Загружаю" else "Verifying"
        retry = f" (attempt {attempt})" if attempt else ""
        return f"{verb} {name}{retry} · {progress}"
    match = re.fullmatch(r"Не удалось (загрузить|сохранить) (?:модель )?(.+?)\. (.+)", message)
    if match:
        action, name, reason = match.groups()
        if action == "сохранить":
            reason = reason.removeprefix("Проверьте доступ и место на диске. ")
            return f"Could not save {name}. Check permissions and disk space. {reason}"
        return f"Could not download {name}. {_EN.get(reason, reason)}"
    for template, translation in _ERRORS.items():
        before, _, after = template.partition("{}")
        if message.startswith(before) and message.endswith(after):
            return translation.format(message.removeprefix(before).removesuffix(after))
    return message
