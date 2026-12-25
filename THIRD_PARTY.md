# Сторонние компоненты и права на материалы

**Текущий режим отделения вокала предназначен для исследований.** Для обычного домашнего караоке разрешение на использование весов Demucs не подтверждено. Для коммерческого применения потребуются другие модели или отдельные разрешения на Demucs и MMS.

## Модели

Установщик загружает [веса](karaoke/models.py) из источников разработчиков. Условия их использования действуют и при локальной загрузке.

| Модель | Что разрешено и что стоит учитывать |
| --- | --- |
| [Hybrid Demucs, HDEMUCS_HIGH_MUSDB_PLUS](https://github.com/pytorch/audio/blob/v2.8.0/src/torchaudio/pipelines/_source_separation_pipeline.py#L72-L85) | MIT относится к коду Demucs. [Автор указал научные цели для весов](https://github.com/facebookresearch/demucs/issues/327). В [актуальном описании](https://github.com/adefossez/demucs#license) он отмечает неопределённость лицензии из-за обучающих данных MUSDB и Meta. Отдельного разрешения для `hdemucs_high_trained.pt` в TorchAudio 2.8 не указано. |
| [MMS_FA](https://github.com/pytorch/audio/blob/v2.8.0/src/torchaudio/pipelines/_wav2vec2/impl.py#L1569-L1605), [Meta, Pratap и соавт.](https://github.com/facebookresearch/fairseq/blob/main/examples/mms/README.md#license) | [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/deed.ru). Только некоммерческое использование. При распространении весов укажите авторов, источник, лицензию и внесённые изменения. |
| [Whisper Small и Turbo](https://github.com/openai/whisper/tree/v20250625#license) | Код и веса под [MIT](https://github.com/openai/whisper/blob/v20250625/LICENSE), © 2022 OpenAI. При распространении сохраните уведомление об авторских правах и текст лицензии. |

## Публикация исходников

В репозиторий входят код конвертера и сценарии установки под [MIT](LICENSE). Условия MIT проекта не распространяются на сторонние файлы. Не включайте в коммит или архив исходников `.tools`, `.venv`, `.models`, записи, тексты песен, фотографии, ролики и рабочие папки `*.karaoke`.

Для транслитерации используется [uroman 1.3.1.1](https://pypi.org/project/uroman/1.3.1.1/). Сохраните обязательное упоминание из [LICENSE.txt](https://github.com/isi-nlp/uroman/blob/master/LICENSE.txt).

> This project uses the universal romanizer software 'uroman' written by Ulf Hermjakob, USC Information Sciences Institute (2015-2020)

Ulf Hermjakob, Jonathan May, Kevin Knight. [Out-of-the-box Universal Romanization Tool uroman](https://aclanthology.org/P18-4003/), ACL 2018.

## Распространение готовой сборки

Если раздаёте установленные библиотеки, исполняемые файлы или автономный установщик, проверьте весь комплект, включая косвенные зависимости. Приложите требуемые тексты лицензий и уведомления об авторских правах. Ссылок из этой памятки для этого недостаточно.

- **Интерфейс и числа.** [PySide6 Essentials](https://pypi.org/project/PySide6-Essentials/6.8.3/), [Shiboken6](https://pypi.org/project/shiboken6/6.8.3/) и используемые модули Qt допускают [LGPLv3](https://www.qt.io/development/open-source-lgpl-obligations). [num2words](https://github.com/savoirfairelinux/num2words/blob/v0.5.14/num2words/__init__.py#L5-L9) использует LGPL 2.1 или новее. При выборе LGPL обеспечьте доступ к соответствующим исходникам библиотек с изменениями, возможность замены библиотек и обратного анализа для отладки этих изменений. Проверьте лицензии поставляемых модулей и плагинов Qt.
- **Видео.** [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg/blob/v0.6.0/LICENSE) распространяется под BSD-2-Clause. Приложение вызывает FFmpeg отдельным процессом. В Windows x64 пакет 0.6.0 содержит FFmpeg 7.1 с `libx264`, `--enable-gpl` и `--enable-version3` ([условия сборки](https://github.com/FFmpeg/FFmpeg/blob/n7.1/LICENSE.md)). Команда `ffmpeg -L` для этого файла указывает GPLv3 или новее. При передаче бинарника обеспечьте доступ к полным соответствующим исходникам именно этой сборки, включая скрипты сборки, по [§ 6 GPLv3](https://github.com/FFmpeg/FFmpeg/blob/n7.1/COPYING.GPLv3#L217-L274).
- **Окружение.** Проверьте уведомления [Python](https://docs.python.org/3.11/license.html), [uv](https://github.com/astral-sh/uv#license) (MIT или Apache-2.0), [PyTorch](https://github.com/pytorch/pytorch/blob/v2.8.0/LICENSE) и [NumPy](https://github.com/numpy/numpy/blob/v1.26.4/LICENSE.txt) (BSD-3-Clause), [TorchAudio](https://github.com/pytorch/audio/blob/v2.8.0/LICENSE) (BSD-2-Clause), [Pillow](https://pillow.readthedocs.io/en/stable/about.html#license) (MIT-CMU). Для сборок с CUDA отдельно проверьте [условия NVIDIA](https://docs.nvidia.com/cuda/archive/12.6.3/eula/index.html).

## Готовое видео

Лицензии программ и моделей не дают прав на музыку, фонограмму, текст и изображения. Перед публикацией ролика или минуса проверьте права на каждый материал. [GPL FFmpeg](https://github.com/FFmpeg/FFmpeg/blob/n7.1/COPYING.GPLv3#L138-L145) автоматически на MP4 не распространяется. Программа рисует текст на кадрах. [Файлы шрифтов Windows](https://learn.microsoft.com/en-us/typography/fonts/font-faq) в видео и сборку не включаются.
