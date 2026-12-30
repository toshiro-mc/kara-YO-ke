"""Match complete lyrics to the isolated voice on a 20 ms CTC grid."""
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
import warnings

import numpy as np

from .timeline import Word


@dataclass(frozen=True)
class Lyric:
    text: str
    line_end: bool = False


# Skip only isolated headings or a leading section tag. Keep the actual words,
# including backing vocals in parentheses and repeated choruses.
_HEADING = re.compile(
    r"^(?:куплет|припев|бридж|интро|аутро|вступление|проигрыш|переход|"
    r"verse|chorus|pre[- ]?chorus|bridge|intro|outro|instrumental|refrain)"
    r"(?:\s+[\divx]+)?\s*:?$", re.I,
)


def parse_lyrics(text: str) -> list[Lyric]:
    lyrics = []
    for line in text.splitlines():
        line = re.sub(r"^(?:\s*\[[^]]*]\s*:?\s*)+", "", line).strip()
        if not line or _HEADING.fullmatch(line.strip("(): ")):
            continue
        tokens = []
        prefix = ""
        # In Chinese and Japanese, break unspaced text into timed characters
        # so a whole verse cannot become a single karaoke cue.
        for part in re.findall(r"[\u3040-\u30ff\u3400-\u9fff]|[^\s\u3040-\u30ff\u3400-\u9fff]+", line):
            if any(c.isalnum() for c in part):
                tokens.append(prefix + part)
                prefix = ""
            elif tokens:
                tokens[-1] += ("" if part[0] in "。，、？！：；" else " ") + part
            else:
                prefix += part + " "
        lyrics.extend(Lyric(t, i == len(tokens) - 1) for i, t in enumerate(tokens))
    if not lyrics:
        raise ValueError("В текстовом файле нет слов песни.")
    return lyrics


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1251")
    return text


def read_lyrics(path: Path) -> list[Lyric]:
    return parse_lyrics(read_text(path))


def romanize(lyrics: list[Lyric], language: str) -> list[str]:
    import uroman
    from num2words import num2words

    if language == "auto":
        language = "ru" if any(re.search("[а-яё]", item.text, re.I) for item in lyrics) else "en"
    transcriber = uroman.Uroman()

    def say_number(match):
        try:
            return num2words(int(match[0]), lang=language)
        except (NotImplementedError, OverflowError, ValueError):
            return match[0]

    @lru_cache(maxsize=8192)
    def normalize(text):
        expanded = re.sub(r"\d+", say_number, text)
        latin = transcriber.romanize_string(expanded.lower())
        return re.sub("[^a-z]", "", latin.lower()) or "a"
    return [normalize(item.text) for item in lyrics]


def emissions(voice: np.ndarray, device: str, progress: Callable[[float], None]):
    import torch
    from torchaudio.pipelines import MMS_FA

    # Each output frame spans a 400 sample receptive field at a stride of 320.
    # Overlap windows for context, then crop to the same grid across the song.
    stride = 320
    frames = (len(voice) + stride - 1) // stride
    padded = np.pad(voice, (0, frames * stride + 80 - len(voice)))
    model = MMS_FA.get_model(with_star=False).to(device)

    def analyze(block, context, begin, share):
        parts = []
        for start in range(0, frames, block):
            stop = min(start + block, frames)
            left, right = max(0, start - context), min(frames, stop + context)
            data = torch.from_numpy(padded[left * stride:right * stride + 80])
            scores, _ = model(data.unsqueeze(0).to(device))
            parts.append(scores[0, start - left:stop - left].cpu())
            progress(begin + share * stop / frames)
        return torch.cat(parts)

    with torch.inference_mode():
        # A long context helps with fluent phrases, but can suppress repeated
        # vocals under heavy backing. Also score short windows on the same grid.
        scores = analyze(1000, 100, 0, 0.45)
        scores = torch.maximum(scores, analyze(300, 75, 0.45, 0.55))
        if (device == "mps" or (device == "cuda" and torch.version.hip)) and not torch.isfinite(scores).all():
            # Retry on CPU before invalid scores reach the CTC aligner.
            raise RuntimeError("MMS produced non-finite scores on GPU")
        # Discourage aligning a faint echo or a breath in place of a syllable.
        signal = torch.from_numpy(voice).square().view(1, 1, -1)
        power = torch.nn.functional.avg_pool1d(signal, 960, stride, 480).flatten()[:frames]
        db = 10 * power.clamp(min=1e-8).log10()
        scores[:, 1:] -= 0.25 * (-db - 22).clamp(min=0)[:, None]
        return scores.log_softmax(dim=1), db.numpy()


def spans(scores, tokens: list[str]):
    import torch
    from torchaudio.functional import forced_align, merge_tokens
    from torchaudio.pipelines import MMS_FA

    vocab = MMS_FA.get_dict()
    ids = [vocab[c] for token in tokens for c in token]
    repeats = sum(a == b for a, b in zip(ids, ids[1:]))
    if len(ids) + repeats > len(scores):
        raise ValueError("Слишком много слов для этой записи. Проверьте текст и аудиофайл.")
    if len(scores) * len(ids) > 250_000_000:
        raise ValueError("Разделите длинную запись и текст на отдельные песни.")
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=r"torchaudio.*deprecated.*")
        path, probs = forced_align(scores.unsqueeze(0), torch.tensor([ids], dtype=torch.int32))
        chars = merge_tokens(path[0], probs[0].exp())
    result = []
    i = 0
    for token in tokens:
        result.append(chars[i:i + len(token)])
        i += len(token)
    return result


def _quiet_start(levels: np.ndarray, threshold: float, frames: int) -> int:
    """First sustained dip. Ignore short variations in the middle of a note."""
    quiet = 0
    for i, level in enumerate(levels):
        quiet = quiet + 1 if level < threshold else 0
        if quiet == frames:
            return i + 1 - frames
    return len(levels)


def _anchors(chars, db):
    """Select one contiguous group if CTC stretched a word across a rest."""
    groups = [[chars[0]]]
    for left, right in zip(chars, chars[1:]):
        gap = db[left.end:right.start]
        if len(gap) > 25 and _quiet_start(gap, -36, 9) < len(gap):
            groups.append([])
        groups[-1].append(right)

    # In a short interjection an uncertain consonant may land on the previous
    # held note. Prefer the better supported group when letter counts tie.
    best = max(groups, key=lambda group: (len(group), sum(c.score for c in group)))
    first, last = best[0].start, best[-1].end
    if best is not groups[0]:
        # Recover an unrecognised attack immediately before the first vowel.
        for frame in range(first - 1, max(-1, first - 11), -1):
            if db[frame] < -36:
                break
            first = frame
    return first, last


def _vocalise(text: str) -> bool:
    letters = "".join(c for c in text.casefold() if c.isalpha())
    return len(letters) > 1 and letters[0] in "аеёиоуыэюяaeiou" and len(set(letters)) == 1


def word_times(lyrics, matches, db, duration_ms):
    """Refine the CTC letter anchors on the isolated 20 ms vocal envelope."""
    bounds = []
    for lyric, chars in zip(lyrics, matches):
        first, last = _anchors(chars, db)
        if bounds and _vocalise(lyric.text):
            # Repeated vowel letters are sparse anchors anywhere within a
            # single sung run. Follow it back to the last break, leaving room
            # for the preceding word's final phoneme.
            earliest = bounds[-1][1] + 2
            for frame in range(first - 1, earliest - 1, -1):
                if db[frame] < -30:
                    break
                first = frame
        bounds.append((first, last))

    words = []
    for i, ((first, last), lyric) in enumerate(zip(bounds, lyrics)):
        limit = bounds[i + 1][0] if i + 1 < len(bounds) else len(db)
        # CTC often timestamps only the attack. Keep the note as long as
        # the singer sustains it. Stop at the start of a persistent decay
        # rather than filling the echo or waiting for the next lyric.
        tail = db[last:limit]
        if tail.size:
            reference = float(np.percentile(db[first:last], 85))
            floor = max(-38, min(-22, reference - 9))
            last += _quiet_start(tail, floor, min(5, len(tail)))
        start = first * 20
        end = min(duration_ms, limit * 20, max(last * 20, start + 80))
        words.append(Word(lyric.text, start, end, lyric.line_end))
    return words


def align(voice: np.ndarray, sections: list[tuple[int, int, list[Lyric]]], language: str,
          device: str, duration_ms: int, progress: Callable[[float], None]) -> list[Word]:
    """Each text section covers [start, stop) frames on the original timeline."""
    scores, db = emissions(voice, device, lambda p: progress(p * 0.85))
    lyrics = [item for _, _, section in sections for item in section]
    tokens = romanize(lyrics, language)
    all_matches = []
    for start, stop, section in sections:
        i = len(all_matches)
        matches = spans(scores[start:stop], tokens[i:i + len(section)])
        for group in matches:
            for char in group:
                char.start += start
                char.end += start
        all_matches.extend(matches)
        progress(0.85 + 0.15 * len(all_matches) / len(tokens))
    return word_times(lyrics, all_matches, db, duration_ms)
