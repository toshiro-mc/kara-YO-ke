"""Word times always refer to the unpadded recording, in milliseconds."""

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path

from . import i18n


TITLE_MS = 5_000
COUNTDOWN_SECONDS = 4
INTERLUDE_MS = 15_000
FPS = 30


def validate_metadata_fields(fields: list[str] | None) -> None:
    """Stored field selections are canonical lists. Missing means legacy defaults."""
    if fields is None:
        return
    from .audio import METADATA_FFMPEG_KEYS

    if (not isinstance(fields, list) or len(fields) > len(METADATA_FFMPEG_KEYS)
            or any(not isinstance(key, str) or key not in METADATA_FFMPEG_KEYS for key in fields)
            or len(set(fields)) != len(fields)):
        raise ValueError("Проверьте список полей метаданных в проекте.")


@dataclass(frozen=True)
class Word:
    text: str
    start_ms: int
    end_ms: int
    line_end: bool = False


@dataclass
class Project:
    title: str
    artist: str
    duration_ms: int
    words: list[Word]
    images: list[str] = field(default_factory=list)
    label_language: str = field(default_factory=i18n.load_label_language)
    metadata: dict[str, str] = field(default_factory=dict)
    metadata_fields: list[str] | None = None

    def __post_init__(self):
        validate_metadata_fields(self.metadata_fields)
        if self.label_language not in ("ru", "en"):
            raise ValueError("Неизвестный язык надписей в проекте.")
        if not self.words:
            raise ValueError("Не найдено слов. Проверьте запись или добавьте текст песни.")
        prev = 0
        for word in self.words:
            if (not word.text.strip() or type(word.start_ms) is not int or type(word.end_ms) is not int
                    or not prev <= word.start_ms < word.end_ms <= self.duration_ms):
                raise ValueError(f"Проверьте время слова «{word.text}» в проекте.")
            prev = word.end_ms

    @property
    def pad_ms(self) -> int:
        return max(0, TITLE_MS + COUNTDOWN_SECONDS * 1000 - self.words[0].start_ms)

    def save(self, path: Path):
        data = {"version": 1, **asdict(self)}
        if not data.get("metadata"):
            data.pop("metadata", None)
        if self.metadata_fields is None:
            data.pop("metadata_fields")
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path: Path):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if data.pop("version", None) != 1:
            raise ValueError("Неизвестная версия проекта.")
        data["words"] = [Word(**item) for item in data["words"]]
        raw_meta = data.pop("metadata", None)
        if raw_meta is not None:
            if not isinstance(raw_meta, dict):
                raise ValueError("Проверьте метаданные в проекте.")
            data["metadata"] = {str(k): str(v) for k, v in raw_meta.items() if v is not None and str(v).strip()}
        return cls(**data)
