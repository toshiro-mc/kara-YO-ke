"""Lay out word-aligned, progressively filled lyrics on a 1920 × 1080 canvas."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from math import cos, pi, sin
import sys
from unicodedata import east_asian_width

from PIL import ImageFont

from .i18n import TIMER_LABELS
from .timeline import COUNTDOWN_SECONDS, FPS, INTERLUDE_MS, TITLE_MS, Project, Word

FONT_SIZE = 124
TEXT_WIDTH = 1570
ROW_Y = (310, 444, 636, 770)
COUNTDOWN_Y = 144
RING_FRAMES = COUNTDOWN_SECONDS * FPS
MIN_INTRO_TIMER_MS = 1_000
# ASS stores colour channels in BGR order. Amber (#FFAC14) contrasts with
# both the white unsung words and the cool grey of the upcoming pair.
SUNG = r"\1c&H14ACFF&"
PANEL_OPACITY = 128


@dataclass(frozen=True)
class Panel:
    """Same black backing shape in the live player and in exported subtitles."""
    x: int
    y: int
    width: int
    height: int
    radius: int = 40

    def drawing(self) -> str:
        # Cubic Bézier approximation of a rounded rectangle in ASS drawing mode.
        x, y, r = self.x, self.y, self.radius
        right, bottom = x + self.width, y + self.height
        k = round(r * .447715)
        return (f"m {x+r} {y} l {right-r} {y} b {right-k} {y} {right} {y+k} {right} {y+r} "
                f"l {right} {bottom-r} b {right} {bottom-k} {right-k} {bottom} {right-r} {bottom} "
                f"l {x+r} {bottom} b {x+k} {bottom} {x} {bottom-k} {x} {bottom-r} "
                f"l {x} {y+r} b {x} {y+k} {x+k} {y} {x+r} {y}")


LYRIC_PANEL = Panel(100, 232, 1720, 616)
BREAK_PANEL = Panel(432, 268, 1056, 432)
COUNTDOWN_PANEL = Panel(882, COUNTDOWN_Y - 78, 156, 156, 78)


@lru_cache(maxsize=1)
def _font():
    paths = ("segoeuib.ttf", "DejaVuSans-Bold.ttf", "arialbd.ttf")
    if sys.platform == "darwin":
        paths = ("/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                 "/System/Library/Fonts/Supplemental/Verdana Bold.ttf")
    for path in paths:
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


def title_panel(project: Project) -> Panel:
    artist = _safe(project.artist).upper()
    width = max(_width(_safe(project.title)) * 148 / FONT_SIZE,
                _width(artist) * 60 / FONT_SIZE + len(artist) * 5)
    half = min(860, max(360, round(width / 2) + 80))
    return Panel(960 - half, 304 if artist else 376, 2 * half, 392 if artist else 268)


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


@dataclass(frozen=True)
class Section:
    """Display times include leading silence. Word times stay relative to the recording."""

    start_ms: int
    first_ms: int
    finish_ms: int
    lines: list[list[Word]]

    @property
    def count_ms(self):
        return self.first_ms - COUNTDOWN_SECONDS * 1000


def sections(project: Project) -> list[Section]:
    """Split before grouping lines so that no preview can cross an interlude."""
    words, pad = project.words, project.pad_ms
    begin = 0
    result = []
    for stop in range(1, len(words) + 1):
        last = words[stop - 1]
        if stop < len(words) and words[stop].start_ms - last.end_ms <= INTERLUDE_MS:
            continue
        first = words[begin].start_ms + pad
        if begin:
            start = words[begin - 1].end_ms + pad
        else:
            count = first - COUNTDOWN_SECONDS * 1000
            start = TITLE_MS if count - TITLE_MS >= MIN_INTRO_TIMER_MS else count
        finish = last.end_ms + pad
        if stop == len(words):
            finish = min(project.duration_ms + pad, finish + 2000)
        result.append(Section(start, first, finish, lyric_lines(words[begin:stop])))
        begin = stop
    return result


def _clock(cs: int) -> str:
    hours, cs = divmod(cs, 360000)
    minutes, cs = divmod(cs, 6000)
    seconds, cs = divmod(cs, 100)
    return f"{hours}:{minutes:02}:{seconds:02}.{cs:02}"


@lru_cache(maxsize=RING_FRAMES + 1)
def _ring(remaining: int) -> str:
    """An annular sector, drawn clockwise from twelve o'clock."""
    points = []
    for radius, indices in ((71, range(remaining + 1)), (65, reversed(range(remaining + 1)))):
        for i in indices:
            angle = i * 2 * pi / RING_FRAMES
            points.append(f"{round(960 + radius * sin(angle))} {round(COUNTDOWN_Y - radius * cos(angle))}")
    return "m " + points[0] + " l " + " ".join(points[1:])


def _scale(value: str, size: int, spacing: int = 0) -> str:
    width = _width(value) * size / FONT_SIZE + spacing * len(value)
    factor = max(1, min(100, int(100 * TEXT_WIDTH / max(1, width))))
    return rf"\fscx{factor}\fscy{factor}"


def make_ass(project: Project, *, include_lyric_panel: bool = True) -> str:
    """Use absolute centisecond boundaries to avoid accumulating rounding drift."""
    pad = project.pad_ms
    intro_label, break_label = TIMER_LABELS[project.label_language]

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

    drawing = r"\an7\pos(0,0)\bord0\shad0\p1"

    def panel(start: int, end: int, shape: Panel, fade: str = ""):
        event(start, end, drawing + rf"\1c&H000000&\1a&H{255 - PANEL_OPACITY:02X}&" + fade,
              shape.drawing(), 0)

    def title_card(end: int):
        panel(0, end, title_panel(project), r"\fad(0,300)")
        title, artist = _safe(project.title), _safe(project.artist).upper()
        y = 558 if artist else 510
        event(0, end, rf"\pos(960,{y})\fs148\blur1.6\fad(0,300)" + _scale(title, 148), title)
        if artist:
            event(0, end, r"\pos(960,408)\fs60\fsp5\1c&HCCF668&\fad(0,300)"
                  + _scale(artist, 60, 5), artist)

    def track_progress():
        # A 6 px fill with a 2 px opaque frame, aligned to YUV 4:2:0 pixels.
        # Cover the full video, including any silence and the instrumental outro.
        duration_ms = pad + project.duration_ms
        end = (duration_ms + 9) // 10
        last_frame_ms = (duration_ms * FPS // 1000 - 1) * 1000 // FPS
        bar = "m 2 1072 l 1918 1072 1918 1078 2 1078"
        event(0, end, drawing + r"\bord2\3c&H1D0F08&\3a&H00&\1c&H6B5548&", bar, 0)
        event(0, end, drawing + r"\1c&HB3C668&\clip(0,0,2,1080)"
              rf"\t(0,{last_frame_ms},\clip(0,0,1918,1080))", bar)

    def interlude(begin: int, count: int, first: int, label: str):
        panel(begin, count, BREAK_PANEL)
        # Progress runs to the lyrics preview. The clock runs to the vocal
        # entry, so 00:05 is followed immediately by the normal 4–3–2–1.
        event(begin, count, r"\pos(960,350)\fs64\fsp2\1c&HCCF668&\blur1", label)
        bar = ("m 528 610 l 1392 610 b 1404 610 1404 628 1392 628 "
               "l 528 628 b 516 628 516 610 528 610")
        event(begin, count, drawing + r"\alpha&HB0&", bar, 0)
        event(begin, count, drawing + r"\1c&HCCF668&\clip(0,0,518,1080)"
              r"\t(\clip(0,0,1402,1080))", bar)
        for remaining in range((first - begin + 99) // 100, COUNTDOWN_SECONDS, -1):
            start = first - remaining * 100
            minutes, seconds = divmod(remaining, 60)
            event(max(begin, start), start + 100, r"\pos(960,482)\fs180\blur1.3",
                  f"{minutes:02}:{seconds:02}")

    def countdown(count: int, first: int):
        panel(count, first, COUNTDOWN_PANEL)
        event(count, first, drawing + r"\alpha&HCE&", _ring(RING_FRAMES), 0)
        for i in range(RING_FRAMES):
            event(count + round(i * 100 / FPS), count + round((i + 1) * 100 / FPS),
                  drawing + r"\1c&HCCF668&", _ring(RING_FRAMES - i))
        for i in range(COUNTDOWN_SECONDS):
            start = count + i * 100
            event(start, start + 100, rf"\pos(960,{COUNTDOWN_Y - 6})\fs108\bord0\shad0\fad(0,75)",
                  str(COUNTDOWN_SECONDS - i))

    def sing(lines: list[list[Word]], count: int, finish: int):
        if include_lyric_panel:
            panel(count, finish, LYRIC_PANEL)
        # Each pair owns two fixed rows from preview to the next pair's
        # first word. Only the opposite pair is replaced at that instant.
        pair_starts = [at(line[0].start_ms) for line in lines[::2]]
        for pair, active in enumerate(pair_starts):
            show = count if pair < 2 else pair_starts[pair - 1]
            hide = pair_starts[pair + 1] if pair + 1 < len(pair_starts) else finish
            for i in range(pair * 2, min(pair * 2 + 2, len(lines))):
                text = lyrics(lines[i], timed=False)
                position = rf"\pos(960,{ROW_Y[i % 4]})\blur1.3" + _scale(text, FONT_SIZE)
                start = at(lines[i][0].start_ms)
                if pair:
                    # The baseline and font stay fixed as a preview becomes active.
                    fade = r"\fad(140,0)" if active - show >= 28 else ""
                    event(show, active, position + r"\1c&HDFD5CD&" + fade, text)
                event(active if pair else show, start, position, text)
                event(start, hide, position + SUNG, lyrics(lines[i], timed=True))

    track_progress()
    for index, section in enumerate(sections(project)):
        start, count, first, finish = ((ms + 5) // 10 for ms in (
            section.start_ms, section.count_ms, section.first_ms, section.finish_ms,
        ))
        if index == 0:
            title_card(start)
        if start < count:
            interlude(start, count, first, break_label if index else intro_label)
        countdown(count, first)
        sing(section.lines, count, finish)

    return "\n".join(result) + "\n"
