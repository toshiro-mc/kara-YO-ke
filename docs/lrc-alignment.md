# LRC Lyrics and Soft-Anchored Alignment

[Back to the advanced guide](advanced.md) · [Back to the README](../README.md)

Kara-YO-ke natively accepts timestamped `.lrc` lyrics files alongside `.txt` (by sidecar auto-detection in queues, drag-and-drop, the lyrics editor, pasted LRC text, or `--lyrics` on the command line).

Rather than trusting coarse line-level LRC timestamps directly—or slicing the song into rigid hard windows that can clip words or cause overlapping cues—Kara-YO-ke uses LRC timestamps as **soft anchors** inside CTC forced alignment while preserving 20 ms word-level acoustic timing from `MMS_FA`.

## Pipeline architecture

```text
  Isolated vocals (voice, 16 kHz)            LRC file ([MM:SS.xx] lines)
                 |                                        |
                 v                                        v
  +-----------------------------+          +-------------------------------+
  | 1. MMS_FA neural model      |          | parse_lrc() + romanize()      |
  |    (GPU, wav2vec2)          |          | -> tokens + line windows      |
  +-----------------------------+          +-------------------------------+
                 |                                        |
                 | scores[T, 28] (20 ms grid)             | [start_ms, end_ms]
                 | + vocal energy envelope db[T]          |
                 +-------------------+--------------------+
                                     |
                                     v
                     +-------------------------------+
                     | 2a. Global offset estimation  |
                     |     & LRC validation vs db[T] |
                     +-------------------------------+
                                     |
                         valid?      |      mismatch / low corr?
                    +----------------+----------------+
                    |                                 |
                    v                                 v
    +-------------------------------+   +-------------------------------+
    | 2b. Soft-anchored CTC Viterbi |   | Fallback: unconstrained CTC   |
    |     (Numba, +/-1.5 s free     |   | forced_align (plain text)     |
    |     zone + gentle outside     |   +-------------------------------+
    |     linear penalty)           |                 |
    +-------------------------------+                 |
                    |                                 |
                    +----------------+----------------+
                                     |
                                     v
                     Word-level karaoke timestamps (20 ms)
```

## How each stage works

1. **Unchanged acoustic model (`MMS_FA`):**
   `MMS_FA` only receives the isolated vocal waveform (`voice`). It produces the frame-level log-probability matrix `scores[T, 28]` on a 20 ms grid and the vocal level envelope `db[T]`. No model weights or training changes are required.

2. **LRC parsing (`parse_lrc` / `parse_lyrics_document`):**
   - Recognizes standard `[MM:SS.xx]`, `[MM:SS.xxx]`, `[MM:SS:xx]`, and `[MM:SS]` timestamps, including multi-timestamp lines for repeated choruses (e.g. `[00:36.08][01:45.12] Chorus`).
   - Ignores LRC metadata headers (`[ar:]`, `[ti:]`, `[al:]`, `[by:]`, etc.), applies `[offset:ms]` if present, strips enhanced word tags (`<00:36.50>`), and skips standalone musical note symbols.
   - Uses empty timestamp lines (`[00:54.70]`) as explicit end-of-line markers before dropping them from the lyrics list.
   - Detects timestamps in both pasted text and files. If some lyric lines have no leading timestamp, the app aligns the complete text in file order without timing hints.

3. **Global offset estimation and source validation (`estimate_lrc_offset`):**
   - Correlates the binary mask of LRC line intervals against active vocal frames (`db > -30 dB`) across shifts of `±5.0 s` in 100 ms steps.
   - Automatically compensates for release/mastering intro shifts (for example, an LRC shifted by `+3.0 s`).
   - Validates that the shifted LRC actually matches the recording's vocal activity. If the LRC belongs to a different version (such as a studio LRC paired with a live acoustic recording or remix), soft anchors are disabled automatically and alignment falls back to unconstrained CTC using the cleaned text.

4. **Soft-anchored CTC Viterbi decoding (`spans` with `anchors`):**
   - Every romanized character receives its line's shifted interval expanded by a `±1.5 s` zero-penalty comfort margin `[lo, hi]`.
   - **Inside `[lo, hi]`:** penalty is `0`, so `MMS_FA` acoustic emissions decide exact word onset and sustain boundaries with zero bias.
   - **Outside `[lo, hi]`:** non-blank character emissions incur a gentle linear penalty (`0.25` log-prob/s, capped at `5.0` per frame). Blank/silence states incur no penalty, leaving instrumental breaks untouched.
   - Because the decoder solves a single global monotonic CTC Viterbi path (compiled with `numba`), adjacent words and lines can never overlap, words slightly outside a line's margin are never clipped at a hard window edge, and jumps to distant repeated choruses or faint backing echoes are prevented.
   - When `lam_per_sec = 0`, the Numba decoder matches `torchaudio.functional.forced_align` identically.

## File discovery rules

- For `Song.m4a` (or any supported audio format), the desktop app checks `Song.lrc`, then `Song.txt`.
- In a folder containing a single audio file, it falls back to `lyrics.lrc`, then `lyrics.txt`.
- Drag-and-drop and the lyrics editor file picker accept both `.txt` and `.lrc`.
