# Kara-YO-ke advanced guide

[Back to the README](../README.md)

Run the commands below in PowerShell from the folder containing `Karaoke.cmd`.

## Setup and troubleshooting

Use a short, writable folder on Windows 10 or 11 x64. Allow about 20 GB of free space plus room for your music and exports. The first download is about 5.2 GB for CPU, 6.2 GB for AMD ROCm or 7.5 GB for NVIDIA.

The launcher uses Windows PowerShell 5.1 and `curl.exe` to set up a local copy of Python, FFmpeg and the [required packages](../requirements.txt). It selects the CUDA 12.6 build of PyTorch if it finds `nvidia-smi.exe`, or the AMD ROCm 10.2.0 build on supported discrete Radeon GPUs (`gfx1100`–`gfx1102` and `gfx1200`–`gfx1201`, such as RX 7600–7900 and RX 9060–9070). GPU acceleration needs a compatible NVIDIA or AMD Radeon Adrenalin driver. If neither is available, conversion runs on the CPU.

| What happened | What to do |
| --- | --- |
| Windows blocked `setup.ps1` | Inspect the script and verify its source. For a trusted copy, open the script’s **Properties**, select **Unblock** and apply the change. |
| A download stopped | Run `Karaoke.cmd` again. Model and PyTorch downloads resume when the server supports it. |
| Setup failed | Check `.tools\setup.log` for package and runtime errors. Remove private paths before sharing the log. |
| You moved the app | Copy the source files and optionally `.models`. Run setup in the new folder to rebuild the Python environment with the correct paths. Copy your library separately. |

| Task | Command |
| --- | --- |
| Install or check readiness in the console | `.\Karaoke.cmd --setup` |
| Switch to the CPU build | `powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\setup.ps1 -Cpu` |
| Verify model checksums and replace missing or damaged files | `.\.venv\Scripts\python.exe -m karaoke setup` |
| Detect hardware again, reinstall packages and verify models | `powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\setup.ps1 -Repair` |

Add `-NoGui` to either `setup.ps1` command for console-only setup. The app keeps its runtime in `.tools` and `.venv`, models in `.models` and preferences in `.tools\settings.json`. After setup, conversion works offline unless a component needs downloading.

## Files and queues

The desktop app accepts MP3, WAV, FLAC, M4A, OGG, OPUS, AAC and WMA. It reads the artist and title from audio tags or falls back to a filename like `Artist - Title.mp3`.

Select a row to check its lyrics before starting the queue. All songs share the same background, format and destination. If one fails, the queue continues. Select the failed row to see the error. **Cancel** keeps completed songs. Click **Start queue** again to retry unfinished ones.

On GPU systems, multi-song queues run in a single worker process and pipeline AI stages on the GPU alongside MP4 or KYO export on the CPU and hardware video encoder. On CPU-only systems, queues stay strictly sequential so AI inference and rendering do not contend for the same cores.

The default KYO library is the `Library` folder inside the app folder. It scans only the top level. You can also drop a single KYO file onto the app to play it directly. **… → Remove from library** moves the selected file to the Recycle Bin after confirmation.

## Lyrics and timing

For `Song.mp3` (or any supported audio format), the desktop app looks for `Song.lrc`, then `Song.txt` beside it. It also checks `lyrics.lrc` and `lyrics.txt` if the folder contains only one song. Use **Edit → Clear → Done** to switch to automatic transcription without changing the file.

Timestamped `.lrc` files (or pasted LRC text) are parsed natively and used as **soft anchors** during `MMS_FA` forced alignment, with automatic global offset compensation and fallback to unconstrained alignment if the LRC does not match the recording. See [LRC lyrics and soft-anchored alignment](lrc-alignment.md) for the full pipeline diagram and details.

- Save lyrics as UTF-8, Windows-1251 or UTF-16 with a byte order mark (`.txt` or `.lrc`). Match the exact recording and write out every repeated chorus. The app skips headings such as `[Verse 2]` and LRC metadata tags, and splits long lines as needed.
- Use `Oh-oh-oh` for one continuous highlight or `Oh oh oh` for three separate cues. Spell held words normally. The app estimates their duration from the voice.
- If the words drift out of sync, check for missing repeats or a different arrangement. For incorrect automatic transcription, set **Settings → Song language** or supply the lyrics. You can also [edit individual word times](#re-render-a-project).

Both formats reserve five seconds for the title and four for the countdown. If the first word starts at 1.5 seconds, the app adds 7.5 seconds of silence. Longer intros get a timer if at least one full second remains between the title and the countdown. Gaps longer than 15 seconds trigger a break timer and another four-second countdown.

The player alternates between two pairs of lines. As you start singing one pair, the other updates. Highlighting pauses between words. The timer language controls the headings for intros and instrumental breaks. The **EN / RU** selector changes the interface language independently.

## File formats

**KYO** is a portable ZIP archive. The player draws the lyrics and countdowns during playback. You can render an MP4 from the library using only this file.

| Entry | Contents |
| --- | --- |
| `manifest.json` | Format version 1, song details, timing, label language and media references |
| `lyrics.json` | Words, start and end times, and line breaks |
| `instrumental.opus` | Stereo Ogg Opus backing track at 48 kHz, targeting 192 kb/s |
| `original.opus` | Optional full recording, including the vocals |
| `slide0.jpg`, `slide1.jpg`, … | Optional fitted background photos |

Each KYO file can hold up to two hours of audio, 20,000 words and 128 slides, subject to a 256 MiB total limit. Including the original adds a second audio track. The player extracts media to a temporary directory during playback.

The player starts with the backing track. **Vocals** switches to the original recording at the same position if you included it. Adjust **Speed** from 0.50× to 1.50×, **Pitch** by up to six semitones in either direction and **Tone** from warm to bright. Each song starts with the default settings.

**MP4** uses H.264 video at 1920 × 1080 and 30 fps with stereo AAC audio. Rendering splits longer videos into parallel frame-exact segments, uses AMD AMF hardware H.264 (`h264_amf`) when available with automatic fallback to `libx264`, and pre-composites the static lyric panel onto single-image backgrounds. Converting a recording directly to MP4 also creates a [project folder](#re-render-a-project). Keep that folder if you want to edit timings or export the uncompressed backing track later.

**Backing track exports** use the original speed, pitch and tone without countdown silence. Choose MP3 at 320 kb/s or copy the existing audio directly as Opus from KYO or WAV from an MP4 project.

**Backgrounds** accept PNG, JPEG, WebP and BMP. A slideshow uses files in the top level of the selected folder in natural filename order. For large folders the app samples evenly, aiming for one photo per eight seconds, up to 128 photos. To control the order, select individual photos and drag them into place in **Edit**.

## Command line

`convert` defaults to MP4 beside the input file. Pass `--lyrics` explicitly to use a text file. For KYO, set `--output-dir` to your library folder and add `--include-vocals` if you want the original recording too. You can also pass dB levels to `--include-vocals` (for example `--include-vocals="-7.5;0"` or `--include-vocals=-7.5,0`, or `"include_vocals": "-7.5;0"` / `[-7.5, 0]` in a batch manifest) to mux extra selectable vocal audio tracks into MP4 alongside the default backing track, in the exact order given (from `-30` to `0` dB; `render` also supports this with `--original`).

```powershell
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3"
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3" --lyrics "Song.txt" --format kyo --include-vocals --output-dir Library
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3" --include-vocals="-7.5;0" --background-mode cover --poster-suffix -poster
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3" --language en --label-language en --model small --image "Photos" --output-dir "Videos"
```

Use `--image` once for a folder or repeat it for individual files. Pass `--background-mode cover` (for `convert` or `batch`, or set `"background_mode": "cover"` in a batch manifest) to use the source track's embedded album cover—square artwork is centered at 16:9 over a blurred, dimmed copy of itself, falling back to `--image` / `"images"` (if supplied) or the built-in aurora when no cover is embedded. Pass `--poster-suffix "-poster"` (for `convert`, `render` or `batch`, or set `"poster_suffix"` in a batch manifest) to save the opening title-card frame of each rendered MP4 as a JPEG sidecar (`Song (караоке)-poster.jpg`, compatible with media servers such as Jellyfin; pass `""` for `Song (караоке).jpg`). By default, exports preserve `title,artist,year,album` metadata taken from source tags (falling back to `Artist - Title` from the filename for `title`/`artist`) in MP4 container tags and in `.kyo` `manifest.json`; customize with `--metadata-fields` (or `none` to disable; supported: `title`, `artist`, `year`, `date`, `album`, `album_artist`, `genre`, `track`, `disc`, `composer`, `comment`) and override values via `--metadata key=value` or `"metadata"` in a batch manifest. For integration with another app, add `--json-progress` to get one JSON event per line. Send `cancel` through the standard input pipe to stop the job.

To convert a queue of songs from a JSON manifest in one process, use `batch`. Pass `--staging-dir` (or set `"staging_dir"` in the manifest) when reading from or writing to a slower HDD or network share so inputs are prefetched once onto a fast local disk and finished files are published asynchronously by a dedicated writer thread. Each manifest item may also list `"extra_outputs"` (for example, producing both `.kyo` and `.mp4` from a single AI pass). See [Batch pipeline and staging architecture](batch-pipeline.md) for the lane diagrams.

```powershell
.\.venv\Scripts\python.exe -m karaoke batch "queue.json" --staging-dir ".tools\staging" --json-progress
```

## Re-render a project

The `*.karaoke` folder beside an MP4 contains `instrumental.wav` and `project.json`. The project stores the title, artist, label language, image paths and timed words. Pass the folder or the JSON file to `render` to reuse the existing backing track and timings without running the models again.

```powershell
.\.venv\Scripts\python.exe -m karaoke render "My Project.karaoke"
.\.venv\Scripts\python.exe -m karaoke render "My Project.karaoke" --label-language en --default-background
.\.venv\Scripts\python.exe -m karaoke render "My Project.karaoke" --format kyo --original "Song.mp3" --output-dir Library
```

- **Correct a cue.** Back up `project.json`, then edit `start_ms` and `end_ms` in its `words` array. Use whole milliseconds from the start of the original recording. Keep words in order, within the recording and free of overlaps. Set `line_end` to `true` on the last word of a line. Rendering recalculates silence, breaks and countdowns.
- **Change the visuals.** Keep photos at their saved paths, pass replacement files with `--image` or use `--default-background`. Override the saved labels with `--label-language en` or `--label-language ru`. These options leave the saved project unchanged.
- **Add vocals to KYO.** Supply the exact recording used for the project with `--original` to keep both tracks in sync. Omit this option for a backing track only.

## Models

[Mel-Band RoFormer](https://huggingface.co/KimberleyJSN/melbandroformer) separates the vocals and backing track. Some backing vocals or reverb may remain. [Whisper](https://github.com/openai/whisper) transcribes the vocals when you omit lyrics. Turbo is the default. Small uses less memory.

[MMS_FA](https://docs.pytorch.org/audio/2.8.0/generated/torchaudio.pipelines.MMS_FA.html) aligns the words to the voice on a 20 ms grid. Word boundaries can be off by several frames. Every new conversion uses these **noncommercial** weights, even with supplied lyrics. See [third-party notices](../THIRD_PARTY.md) for model and software licenses.

## Tests

After setup, run the full test suite from the app folder.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```
