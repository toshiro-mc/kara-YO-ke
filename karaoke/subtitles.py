"""Lay out word-aligned, progressively filled lyrics on a 1920 × 1080 canvas."""
from __future__ import annotations

from functools import lru_cache
from math import cos, pi, sin
from typing import TYPE_CHECKING
from unicodedata import east_asian_width

from PIL import ImageFont

if TYPE_CHECKING:
    from .timeline import Project, Word

FONT_SIZE = 124
TEXT_WIDTH = 1570
ROW_Y = (310, 444, 636, 770)
COUNTDOWN_Y = 144
# ASS stores colour channels in BGR order. Amber (#FFAC14) contrasts with
# both the white unsung words and the cool grey of the upcoming pair.
SUNG = r"\1c&H14ACFF&"


@lru_cache(maxsize=1)
def _font():
    for path in ("segoeuib.ttf", "DejaVuSans-Bold.ttf", "arialbd.ttf"):
        try:
            return ImageFont.truetype(path, FONT_SIZE)
        except OSError:
            pass
    return ImageFont.load_default(size=FONT_SIZE)


def _width(text: str) -> float:
    # ASS sizes describe the line height, whereas Pillow uses the em square.
    font = _font()
    # libass uses a fallback font for CJK. Pillow would measure narrow boxes.
    narrow = "".join(c for c in text if east_asian_width(c) not in ("W", "F"))
    return FONT_SIZE * (font.getlength(narrow) / sum(font.getmetrics()) + len(text) - len(narrow))


def _safe(text: str) -> str:
    # Keep metadata and transcripts plain (no ASS override commands or breaks).
    return " ".join(text.split()).translate(str.maketrans({"{": "(", "}": ")", "\\": "\\\u200b"}))


def _separator(previous: Word, current: Word) -> str:
    # Chinese and Japanese words normally run together. An invisible separator
    # still lets the ASS karaoke clock express a pause between them.
    pair = previous.text.rstrip()[-1] + current.text.lstrip()[0]
    return "\u200b" if all("\u3000" <= c <= "\u9fff" for c in pair) else " "


def lyric_lines(words: list[Word]) -> list[list[Word]]:
    """Balance adjacent lines, preferring punctuation or a breath as a break."""
    n = len(words)
    widths = [_width(_safe(w.text)) for w in words]
    space = _width(" ")
    cost = [0.0] * (n + 1)
    cut = [n] * n
    for i in reversed(range(n)):
        width = 0.0
        cost[i] = float("inf")
        for j in range(i, min(i + 12, n)):
            width += widths[j]
            if j > i and _separator(words[j - 1], words[j]) == " ":
                width += space
            # A sustained final note does not add another word to read.
            # Keep its phrase together even when the last vowel is very long.
            onset_span = words[j].start_ms - words[i].start_ms
            if j > i and (width > TEXT_WIDTH or onset_span > 6500):
                break
            gap = words[j + 1].start_ms - words[j].end_ms if j + 1 < n else 0
            end = words[j].text.rstrip().endswith((".", ",", "?", "!", "…", ";", ":", "。", "！", "？"))
            # One additional line should be worth the extra reading time.
            score = 1.0 + 2.5 * (1 - width / TEXT_WIDTH) ** 2 + cost[j + 1]
            if end or gap > 270:
                score -= 0.9
            elif j + 1 < n and not words[j].line_end and words[j + 1].text[0].isupper():
                # Whisper sometimes capitalizes a new phrase without punctuation.
                score -= 0.75
            if score < cost[i]:
                cost[i], cut[i] = score, j + 1
            if words[j].line_end or gap >= 850:
                break
    lines = []
    i = 0
    while i < n:
        lines.append(words[i:cut[i]])
        i = cut[i]
    return lines


def _clock(cs: int) -> str:
    hours, cs = divmod(cs, 360000)
    minutes, cs = divmod(cs, 6000)
    seconds, cs = divmod(cs, 100)
    return f"{hours}:{minutes:02}:{seconds:02}.{cs:02}"


def _ring(remaining: int) -> str:
    """An annular sector, drawn clockwise from twelve o'clock."""
    points = []
    for radius, indices in ((71, range(remaining + 1)), (65, reversed(range(remaining + 1)))):
        for i in indices:
            angle = i * 2 * pi / 120
            points.append(f"{round(960 + radius * sin(angle))} {round(COUNTDOWN_Y - radius * cos(angle))}")
    return "m " + points[0] + " l " + " ".join(points[1:])


def _scale(value: str, size: int, spacing: int = 0) -> str:
    width = _width(value) * size / FONT_SIZE + spacing * len(value)
    factor = max(1, min(100, int(100 * TEXT_WIDTH / max(1, width))))
    return rf"\fscx{factor}\fscy{factor}"


def make_ass(project: Project) -> str:
    """Use absolute centisecond boundaries to avoid accumulating rounding drift."""
    pad = project.pad_ms

    def at(ms: int) -> int:
        return (ms + pad + 5) // 10

    def lyrics(line: list[Word], timed: bool) -> str:
        pieces = []
        cursor = at(line[0].start_ms)
        for index, word in enumerate(line):
            start = at(word.start_ms)
            if index:
                # Only the space consumes the pause. The prior word stays filled.
                if timed:
                    pieces.append(rf"{{\k{start - cursor}}}")
                pieces.append(_separator(line[index - 1], word))
            cursor = at(word.end_ms)
            if timed:
                pieces.append(rf"{{\kf{cursor - start}}}")
            pieces.append(_safe(word.text))
        return "".join(pieces)

    lines = lyric_lines(project.words)
    if not lines:
        raise ValueError("Нет слов для отображения в видео.")
    text = [lyrics(line, timed=False) for line in lines]
    result = [f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Main,{_font().getname()[0]},{FONT_SIZE},&H00FFFFFF,&H00FFFFFF,&H10130908,&H840C0704,-1,0,0,0,100,100,0,0,1,3.2,2,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"""]

    def event(start: int, end: int, tags: str, value: str, layer: int = 1):
        if start < end:
            result.append(f"Dialogue: {layer},{_clock(start)},{_clock(end)},Main,,0,0,0,,"
                          + "{" + tags + "}" + value)

    first = at(lines[0][0].start_ms)
    count = first - 400
    total = at(project.duration_ms)
    intro = count >= 200
    if intro:
        title, artist = _safe(project.title), _safe(project.artist).upper()
        y = 558 if artist else 510
        event(0, count, rf"\pos(960,{y})\fs148\blur1.6\fad(0,300)" + _scale(title, 148), title)
        if artist:
            event(0, count, r"\pos(960,408)\fs60\fsp5\1c&HCCF668&\fad(0,300)"
                  + _scale(artist, 60, 5), artist)

    drawing = r"\an7\pos(0,0)\bord0\shad0\p1"
    event(count, first, drawing + r"\alpha&HCE&", _ring(120), 0)
    for i in range(120):
        event(count + round(i * 100 / 30), count + round((i + 1) * 100 / 30),
              drawing + r"\1c&HCCF668&", _ring(120 - i))
    for i in range(4):
        start = count + i * 100
        event(start, start + 100, rf"\pos(960,{COUNTDOWN_Y - 6})\fs108\bord0\shad0\fad(0,75)", str(4 - i))

    # Each pair owns two fixed rows from its preview until the next pair
    # starts singing. Only the opposite pair is replaced at that instant.
    initial = count if intro else 0
    pair_starts = [at(line[0].start_ms) for line in lines[::2]]
    finish = min(total, at(lines[-1][-1].end_ms) + 200)
    for pair, active in enumerate(pair_starts):
        show = initial if pair < 2 else pair_starts[pair - 1]
        hide = pair_starts[pair + 1] if pair + 1 < len(pair_starts) else finish
        for i in range(pair * 2, min(pair * 2 + 2, len(lines))):
            position = rf"\pos(960,{ROW_Y[i % 4]})\blur1.3" + _scale(text[i], FONT_SIZE)
            start = at(lines[i][0].start_ms)
            if pair:
                # Only a new preview fades in. Its baseline and font never
                # change as it becomes the current pair.
                fade = r"\fad(140,0)" if active - show >= 28 else ""
                event(show, active, position + r"\1c&HDFD5CD&" + fade, text[i])
            event(active if pair else show, start, position, text[i])
            event(start, hide, position + SUNG, lyrics(lines[i], timed=True))

    return "\n".join(result) + "\n"
