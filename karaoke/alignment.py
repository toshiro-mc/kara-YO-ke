"""Match complete lyrics to the isolated voice on a 20 ms CTC grid."""
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re
import warnings

import numpy as np

from .metal import fix_linear_bias
from .timeline import Word


@dataclass(frozen=True)
class Lyric:
    text: str
    line_end: bool = False


@dataclass(frozen=True)
class TimedLine:
    start_ms: int
    end_ms: int
    lyrics: list[Lyric]


@dataclass(frozen=True)
class LyricsDocument:
    lyrics: list[Lyric]
    timed_lines: list[TimedLine] | None = None


_LRC_TIMESTAMP = re.compile(r"\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]\s*")
_LRC_WORD_TAG = re.compile(r"<\d{1,2}:\d{2}(?:[.:]\d{1,3})?>")
_LRC_META = re.compile(r"^\[([a-zA-Z]+):(.*)\]$")
_LRC_DEFAULT_MAX_LINE_MS = 12_000
_ANCHOR_MARGIN_S = 1.5
_ANCHOR_LAMBDA = 0.25
_ANCHOR_MAX_PENALTY = 5.0
_MIN_LRC_CORRELATION = 0.20
_MIN_DENSE_CORRELATION = 0.08
_MIN_DENSE_OVERLAP = 0.65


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


def parse_lrc(text: str, duration_ms: int | None = None) -> list[TimedLine] | None:
    """Parse timestamped LRC text into chronological TimedLine entries, or None if plain text."""
    raw_entries: list[tuple[int, str]] = []
    untimed: list[str] = []
    meta_offset_ms = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        meta = _LRC_META.fullmatch(line)
        if meta:
            if meta.group(1).lower() == "offset":
                try:
                    meta_offset_ms = int(meta.group(2).strip())
                except ValueError:
                    pass
            continue
        starts = []
        pos = 0
        while match := _LRC_TIMESTAMP.match(line, pos):
            minutes = int(match.group(1))
            seconds = int(match.group(2))
            frac = match.group(3) or "0"
            starts.append(minutes * 60_000 + seconds * 1_000 + int(frac.ljust(3, "0")))
            pos = match.end()
        if not starts:
            untimed.append(line)
            continue
        body = _LRC_WORD_TAG.sub("", line[pos:]).strip()
        raw_entries.extend((ms, body) for ms in starts)
    if not raw_entries:
        return None
    if untimed:
        # A partially timestamped paste must not silently lose entire verses.
        try:
            parse_lyrics("\n".join(untimed))
        except ValueError:
            pass  # Only headings or musical symbols.
        else:
            return None
    # The offset describes the entire file even when the tag comes last.
    raw_entries.sort(key=lambda entry: entry[0])
    raw_entries = [(max(0, ms - meta_offset_ms), body) for ms, body in raw_entries]

    timed: list[TimedLine] = []
    for index, (start_ms, body) in enumerate(raw_entries):
        if not body:
            continue
        try:
            items = parse_lyrics(body)
        except ValueError:
            continue
        if index + 1 < len(raw_entries):
            next_ms = raw_entries[index + 1][0]
            end_ms = max(start_ms + 500, min(next_ms, start_ms + _LRC_DEFAULT_MAX_LINE_MS))
        else:
            end_ms = start_ms + _LRC_DEFAULT_MAX_LINE_MS
        if duration_ms is not None:
            end_ms = min(duration_ms, end_ms)
            if start_ms >= duration_ms:
                continue
            end_ms = max(start_ms + 1, end_ms)
        timed.append(TimedLine(start_ms=start_ms, end_ms=end_ms, lyrics=items))
    if not timed:
        raise ValueError("В текстовом файле нет слов песни.")
    return timed


def parse_lyrics_document(text: str, duration_ms: int | None = None) -> LyricsDocument:
    """Parse either plain text or timestamped LRC into a unified LyricsDocument."""
    timed = parse_lrc(text, duration_ms=duration_ms)
    if timed is not None:
        return LyricsDocument(
            lyrics=[item for line in timed for item in line.lyrics],
            timed_lines=timed,
        )
    return LyricsDocument(lyrics=parse_lyrics(_LRC_WORD_TAG.sub("", text)), timed_lines=None)


def read_lyrics_document(path: Path, duration_ms: int | None = None) -> LyricsDocument:
    return parse_lyrics_document(read_text(path), duration_ms=duration_ms)


def read_lyrics(path: Path) -> list[Lyric]:
    return read_lyrics_document(path).lyrics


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
    if device == "mps":
        fix_linear_bias(model)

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
        if not torch.isfinite(scores).all():
            # Retry a failed GPU stage before CTC or LRC alignment sees NaNs.
            raise RuntimeError("Модель MMS вернула некорректные оценки для синхронизации.")
        # Discourage aligning a faint echo or a breath in place of a syllable.
        signal = torch.from_numpy(voice).square().view(1, 1, -1)
        power = torch.nn.functional.avg_pool1d(signal, 960, stride, 480).flatten()[:frames]
        db = 10 * power.clamp(min=1e-8).log10()
        scores[:, 1:] -= 0.25 * (-db - 22).clamp(min=0)[:, None]
        return scores.log_softmax(dim=1), db.numpy()


def estimate_lrc_offset(
    lines: list[TimedLine], db: np.ndarray, *, max_shift_s: float = 5.0,
) -> tuple[int, float, float]:
    """Estimate global LRC offset in 20 ms frames and validate against vocal activity."""
    t_len = len(db)
    if not lines or t_len < 10:
        return 0, 0.0, 0.0
    vocal = (db > -30.0).astype(np.float32)
    mask = np.zeros(t_len, dtype=np.float32)
    for line in lines:
        start = max(0, min(t_len, line.start_ms // 20))
        stop = max(start, min(t_len, line.end_ms // 20))
        mask[start:stop] = 1.0
    if mask.sum() < 10 or vocal.sum() < 10:
        return 0, 0.0, 0.0

    v_norm = vocal - vocal.mean()
    m_norm = mask - mask.mean()
    denom = float(np.linalg.norm(v_norm) * np.linalg.norm(m_norm))
    if denom < 1e-6:
        return 0, 0.0, 0.0

    # Both slices must overlap, including on clips shorter than the search radius.
    # Use whole 100 ms steps so the search always evaluates zero shift.
    max_shift = min(int(max_shift_s * 50), t_len - 1) // 5 * 5
    best_shift = 0
    best_score = -2.0
    best_corr = -1.0
    for shift in range(-max_shift, max_shift + 1, 5):
        if shift >= 0:
            corr = float(np.dot(v_norm[shift:], m_norm[:t_len - shift])) / denom
        else:
            corr = float(np.dot(v_norm[:t_len + shift], m_norm[-shift:])) / denom
        # Tiny tie-break preferring smaller shift when correlations are nearly equal.
        score = corr - 0.0005 * abs(shift) / 50.0
        if score > best_score:
            best_score = score
            best_corr = corr
            best_shift = shift

    active_voice = (db > -34.0).astype(np.float32)
    if best_shift >= 0:
        shifted_mask = mask[:t_len - best_shift]
        shifted_voice = active_voice[best_shift:]
    else:
        shifted_mask = mask[-best_shift:]
        shifted_voice = active_voice[:t_len + best_shift]
    marked = float(shifted_mask.sum())
    overlap = float(np.dot(shifted_mask, shifted_voice)) / marked if marked > 0 else 0.0
    return best_shift, best_corr, overlap


def _lrc_anchors_valid(corr: float, overlap: float) -> bool:
    return corr >= _MIN_LRC_CORRELATION or (corr >= _MIN_DENSE_CORRELATION and overlap >= _MIN_DENSE_OVERLAP)


@lru_cache(maxsize=1)
def _soft_viterbi_kernel():
    import numba

    @numba.njit(cache=False)
    def viterbi(
        scores: np.ndarray,
        targets: np.ndarray,
        lo_frames: np.ndarray,
        hi_frames: np.ndarray,
        lam_per_sec: float,
        max_penalty: float,
    ):
        t_len = scores.shape[0]
        target_len = targets.shape[0]
        states = 2 * target_len + 1
        neg_inf = -1e30

        prev = np.full(states, neg_inf, dtype=np.float64)
        curr = np.full(states, neg_inf, dtype=np.float64)
        backptr = np.zeros((t_len, states), dtype=np.uint8)

        prev[0] = scores[0, 0]
        pen0 = 0.0
        if lam_per_sec > 0.0:
            if 0 < lo_frames[0]:
                pen0 = min(max_penalty, lam_per_sec * (lo_frames[0] * 0.02))
            elif 0 > hi_frames[0]:
                pen0 = min(max_penalty, lam_per_sec * (-hi_frames[0] * 0.02))
        prev[1] = scores[0, targets[0]] - pen0

        for t in range(1, t_len):
            blank_emit = scores[t, 0]
            curr[0] = prev[0] + blank_emit
            backptr[t, 0] = 0

            for i in range(target_len):
                s = 2 * i + 1
                best = prev[s]
                src = np.uint8(0)
                if prev[s - 1] > best:
                    best = prev[s - 1]
                    src = np.uint8(1)
                if i > 0 and targets[i] != targets[i - 1] and prev[s - 2] > best:
                    best = prev[s - 2]
                    src = np.uint8(2)

                pen = 0.0
                if lam_per_sec > 0.0:
                    if t < lo_frames[i]:
                        pen = min(max_penalty, lam_per_sec * ((lo_frames[i] - t) * 0.02))
                    elif t > hi_frames[i]:
                        pen = min(max_penalty, lam_per_sec * ((t - hi_frames[i]) * 0.02))

                curr[s] = best + scores[t, targets[i]] - pen
                backptr[t, s] = src

                sb = s + 1
                if prev[s] > prev[sb]:
                    curr[sb] = prev[s] + blank_emit
                    backptr[t, sb] = np.uint8(1)
                else:
                    curr[sb] = prev[sb] + blank_emit
                    backptr[t, sb] = np.uint8(0)

            tmp = prev
            prev = curr
            curr = tmp

        state = states - 1 if prev[states - 1] >= prev[states - 2] else states - 2
        path = np.zeros(t_len, dtype=np.int32)
        probs = np.zeros(t_len, dtype=np.float32)
        for t in range(t_len - 1, -1, -1):
            if state % 2 == 1:
                tok = targets[state // 2]
                path[t] = tok
                probs[t] = scores[t, tok]
            else:
                path[t] = 0
                probs[t] = scores[t, 0]
            state -= int(backptr[t, state])
        return path, probs

    return viterbi


def _build_char_anchors(
    lines: list[TimedLine], tokens: list[str], t_len: int, offset_frames: int,
    *, margin_s: float = _ANCHOR_MARGIN_S,
) -> tuple[np.ndarray, np.ndarray]:
    margin = int(margin_s * 50)
    lo_list: list[int] = []
    hi_list: list[int] = []
    token_idx = 0
    for line in lines:
        lo = max(0, min(t_len - 1, line.start_ms // 20 + offset_frames - margin))
        hi = max(lo, min(t_len - 1, line.end_ms // 20 + offset_frames + margin))
        for _ in line.lyrics:
            char_count = len(tokens[token_idx])
            token_idx += 1
            lo_list.extend([lo] * char_count)
            hi_list.extend([hi] * char_count)
    return np.asarray(lo_list, dtype=np.int32), np.asarray(hi_list, dtype=np.int32)


def spans(scores, tokens: list[str], *, anchors: tuple[np.ndarray, np.ndarray] | None = None,
          lam_per_sec: float = _ANCHOR_LAMBDA, max_penalty: float = _ANCHOR_MAX_PENALTY):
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
    if anchors is not None:
        lo_frames, hi_frames = anchors
        viterbi = _soft_viterbi_kernel()
        path_np, probs_np = viterbi(
            scores.numpy().astype(np.float32, copy=False),
            np.asarray(ids, dtype=np.int32),
            lo_frames, hi_frames, lam_per_sec, max_penalty,
        )
        chars = merge_tokens(torch.from_numpy(path_np), torch.from_numpy(probs_np).exp())
    else:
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
          device: str, duration_ms: int, progress: Callable[[float], None], *,
          timed_lines: list[TimedLine] | None = None) -> list[Word]:
    """Each text section covers [start, stop) frames on the original timeline."""
    scores, db = emissions(voice, device, lambda p: progress(p * 0.85))
    lyrics = [item for _, _, section in sections for item in section]
    tokens = romanize(lyrics, language)
    anchors = None
    if timed_lines and len(sections) == 1:
        section_start, section_stop, section_lyrics = sections[0]
        if len(section_lyrics) == sum(len(line.lyrics) for line in timed_lines):
            offset_frames, corr, overlap = estimate_lrc_offset(timed_lines, db[section_start:section_stop])
            if _lrc_anchors_valid(corr, overlap):
                anchors = _build_char_anchors(
                    timed_lines, tokens, section_stop - section_start, offset_frames,
                )
    all_matches = []
    for start, stop, section in sections:
        i = len(all_matches)
        matches = spans(
            scores[start:stop], tokens[i:i + len(section)],
            anchors=anchors if len(sections) == 1 else None,
        )
        for group in matches:
            for char in group:
                char.start += start
                char.end += start
        all_matches.extend(matches)
        progress(0.85 + 0.15 * len(all_matches) / len(tokens))
    return word_times(lyrics, all_matches, db, duration_ms)
