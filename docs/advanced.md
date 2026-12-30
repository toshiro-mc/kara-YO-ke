# Kara-YO-ke advanced guide

[Back to the README](../README.md)

Run the commands from the extracted app folder in Terminal on macOS or PowerShell on Windows.

## Setup and troubleshooting

Use a writable folder. Allow about 20 GB of free space plus room for your music and exports. The first download includes about 4.3 GB of models. Expect about 4.6 GB total on a Mac, 5.2 GB on Windows CPU, 6.8 GB on AMD or 7.5 GB on NVIDIA.

Both launchers install Python, FFmpeg and the [required packages](../requirements.txt) locally. Keep `.tools`, `.venv`, `.venv-rocm` and `.models` with the app. Preferences live in `.tools/settings.json`. After setup you can convert offline.

| What happened | What to do |
| --- | --- |
| Windows blocked `setup.ps1` | Inspect the script and verify its source. For a trusted copy, open the script’s **Properties**, select **Unblock** and apply the change. |
| Finder says the script is not executable | In Terminal, run `chmod +x Karaoke.command` for the trusted copy, then `./Karaoke.command`. |
| A download stopped | Run the launcher again. Model and PyTorch downloads resume when the server supports it. |
| Setup failed | Check `.tools\setup.log` for package and runtime errors. Remove private paths before sharing the log. |
| You moved the app | Copy the source files and optionally `.models`. Run setup in the new folder to rebuild the Python environment with the correct paths. Copy your library separately. |

### macOS on Apple Silicon

Double-click `Karaoke.command` in Finder or run `./Karaoke.command`. Keep the Terminal window open while you use the app. The launcher uses native arm64 Python 3.11. It needs no preinstalled Python or Homebrew. Intel Macs and running the launcher through Rosetta are unsupported.

The vocal separator, Whisper and the MMS acoustic model use Metal (MPS) when available. Both Whisper models run their encoder and decoder on the GPU. The CPU ranks candidate words and computes final word timings. If an MPS operation fails, the affected stage retries on CPU. The progress label shows the device in use. The player uses Core Audio.

| Task | Terminal |
| --- | --- |
| Install or check readiness without opening the app | `./Karaoke.command --setup` |
| Launch on CPU for this session | `./Karaoke.command --cpu` |
| Reinstall packages and verify models | `./Karaoke.command --setup --repair` |
| Verify models only | `.venv/bin/python -m karaoke setup` |

### Windows 10 and 11 x64

The launcher uses Windows PowerShell 5.1 and `curl.exe`. Automatic selection gives priority to NVIDIA CUDA 12.6 when it finds `nvidia-smi.exe`, then supported Radeon cards on Windows 11, then CPU. Windows CPU and NVIDIA use Python 3.11 in `.venv`. If CUDA is unavailable, conversion runs on the CPU.

| Task | PowerShell |
| --- | --- |
| Install or check readiness in the console | `.\Karaoke.cmd --setup` |
| Switch to the CPU build | `.\Karaoke.cmd --cpu` |
| Verify model checksums and replace missing or damaged files | `.\.venv\Scripts\python.exe -m karaoke setup` |
| Detect hardware again, reinstall packages and verify models | `.\Karaoke.cmd --repair` |

Add `--setup` to a launcher command for console-only setup. An explicit `--cpu` or `--rocm` choice is remembered after successful setup. Run `.\Karaoke.cmd --repair` without either option to restore automatic detection.

### AMD Radeon on Windows 11

For the RX 9070 XT and other cards in [AMD’s Windows support matrix](https://rocm.docs.amd.com/projects/radeon-ryzen/en/docs-7.2.1/docs/compatibility/compatibilityrad/windows/windows_compatibility.html), the launcher installs Python 3.12 and the AMD builds of PyTorch and TorchAudio 2.9.1 in `.venv-rocm`. This environment shares the models and library with the CPU and NVIDIA builds. AMD lists driver **26.2.2** for [ROCm 7.2.1 on Windows](https://rocm.docs.amd.com/projects/radeon-ryzen/en/docs-7.2.1/docs/install/installrad/windows/install-pytorch.html).

1. Run `.\Karaoke.cmd --rocm --setup` to select Radeon explicitly, including on a mixed NVIDIA/AMD system. Check `.tools\setup.log` for the HIP version and detected GPU names.
2. Run `.\Karaoke.cmd` and convert a recording with automatic transcription. Look for **ROCm** during separation, transcription and alignment. A stage that cannot run on the GPU retries on **CPU**.
3. If the driver or runtime fails to load, use `.\Karaoke.cmd --cpu`. After resolving the issue, select `--rocm` again.

## Files and queues

The desktop app accepts MP3, WAV, FLAC, M4A, OGG, OPUS, AAC and WMA. It reads the artist and title from audio tags or falls back to a filename like `Artist - Title.mp3`.

Select a row to check its lyrics before starting the queue. All songs share the same background, format and destination. If one fails, the queue continues. Select the failed row to see the error. **Cancel** keeps completed songs. Click **Start queue** again to retry unfinished ones.

The default KYO library is the `Library` folder inside the app folder. It scans only the top level. You can also drop a single KYO file onto the app to play it directly. **… → Remove from library** moves the selected file to the Trash or Recycle Bin after confirmation.

## Lyrics and timing

For `Song.mp3`, the desktop app looks for `Song.txt` beside it. It also checks `lyrics.txt` if the folder contains only one song. Use **Edit → Clear → Done** to switch to automatic transcription without changing the text file.

- Save lyrics as UTF-8, Windows-1251 or UTF-16 with a byte order mark. Match the exact recording and write out every repeated chorus. The app skips headings such as `[Verse 2]` and splits long lines as needed.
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

**MP4** uses H.264 video at 1920 × 1080 and 30 fps with stereo AAC audio. Converting a recording directly to MP4 also creates a [project folder](#re-render-a-project). Keep that folder if you want to edit timings or export the uncompressed backing track later.

**Backing track exports** use the original speed, pitch and tone without countdown silence. Choose MP3 at 320 kb/s or copy the existing audio directly as Opus from KYO or WAV from an MP4 project.

**Backgrounds** accept PNG, JPEG, WebP and BMP. A slideshow uses files in the top level of the selected folder in natural filename order. For large folders the app samples evenly, aiming for one photo per eight seconds, up to 128 photos. To control the order, select individual photos and drag them into place in **Edit**.

## Command line

On macOS, use `.venv/bin/python` in place of `.\.venv\Scripts\python.exe` in all examples below. For Radeon, use `.\.venv-rocm\Scripts\python.exe`.

```sh
.venv/bin/python -m karaoke convert "Song.mp3" --format kyo --include-vocals --output-dir Library
KARAOKE_CPU=1 .venv/bin/python -m karaoke convert "Song.mp3" --lyrics "Song.txt"
```

`convert` defaults to MP4 beside the input file. Pass `--lyrics` explicitly to use a text file. For KYO, set `--output-dir` to your library folder and add `--include-vocals` if you want the original recording too.

```powershell
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3"
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3" --lyrics "Song.txt" --format kyo --include-vocals --output-dir Library
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3" --language en --label-language en --model small --image "Photos" --output-dir "Videos"
```

Use `--image` once for a folder or repeat it for individual files. For integration with another app, add `--json-progress` to get one JSON event per line. Send `cancel` through the standard input pipe to stop the job.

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

After setup, run the full test suite from the app folder. On macOS, the optional device test sends digital silence to the default output and checks the playback clock, seeking and effects.

```sh
KARAOKE_TEST_AUDIO=1 .venv/bin/python -m unittest discover -s tests -v
```

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\tests\test_windows_setup.ps1
```

### Comparing Whisper on Apple Silicon

Run `.venv/bin/python -m tools.benchmark_whisper` after setup. The [benchmark](../tools/benchmark_whisper.py) uses the Mac’s Milena, Samantha and Daniel voices to synthesize four short and long Russian and English recordings. It checks where both networks ran and alternates CPU and GPU order. Each pass loads the model once per file and uses automatic language detection, FP32 and a beam size of five.

The reported times cover Whisper only. They exclude speech synthesis, vocal separation, word alignment and export. Word and character error rates ignore case and punctuation and treat Russian **ё** and **е** as equivalent. English spelling variants count as differences. Synthetic speech is useful for detecting regressions across devices. Singing with backing vocals and reverb can give different results.

On an Apple M5 Max running macOS 27.2.1, PyTorch 2.8.0 with six CPU threads and Whisper 20250625, the four files totaled 97.8 seconds and 286 words. Each time below is the median of three passes over the full set.

| Model | CPU including load | Metal including load | Speedup | CPU inference | Metal inference | Word errors on each device |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Turbo | 40.96 s | 19.21 s | 2.13× | 30.85 s | 8.96 s | 3 (1.05%) |
| Small | 25.79 s | 14.91 s | 1.73× | 22.99 s | 10.84 s | 7 (2.45%) |

For each model, CPU and Metal produced identical text in every pass. Turbo's three differences from the reference were “neighbor” for “neighbour” and two instances of “theater” for “theatre”.
