# Kara-YO-ke advanced guide

[Back to the README](../README.md)

Open the extracted app folder in Terminal on macOS or PowerShell on Windows.

## Setup and troubleshooting

Use a writable folder and allow about 20 GB of free space plus room for your music and exports. The first download is about 4.6 GB on Apple Silicon. On Windows, expect about 5.2 GB for CPU, 6.2 GB for AMD ROCm or 7.5 GB for NVIDIA.

Both launchers install Python 3.11, FFmpeg and the [required packages](../requirements.txt) locally. Keep `.tools`, `.venv` and `.models` with the app. Preferences live in `.tools/settings.json`. After setup, conversion works offline unless a component needs downloading.

| What happened | What to do |
| --- | --- |
| Windows blocked `setup.ps1` | Inspect the script and verify its source. For a trusted copy, open the script’s **Properties**, select **Unblock** and apply the change. |
| Finder says the script is not executable | For a trusted copy, run `chmod +x Karaoke.command` in Terminal and then `./Karaoke.command`. |
| A download stopped | Run the launcher again. Model and PyTorch downloads resume when the server supports it. |
| Setup failed | Check `.tools/setup.log` for package and runtime errors. Remove private paths before sharing the log. |
| You moved the app | Copy the source files and optionally `.models`. Run setup in the new folder to rebuild the Python environment with the correct paths. Copy your library separately. |
| Windows still uses the CPU on a supported Radeon | Run `.\Karaoke.cmd --rocm --setup` to switch an existing installation. |

### macOS on Apple Silicon

Double-click `Karaoke.command` in Finder or run `./Karaoke.command`. Keep Terminal open while using the app. The launcher requires a native arm64 session. It installs its own Python and needs no Homebrew. Intel Macs and Rosetta are unsupported.

The vocal separator, Whisper encoder and decoder, and MMS acoustic model use Metal (MPS) when available. Whisper ranks word candidates on the CPU. If an operation fails on MPS, the affected stage can retry on the CPU. The progress label shows this switch. The player sends audio through Core Audio.

| Task | Terminal |
| --- | --- |
| Install or check readiness without opening the app | `./Karaoke.command --setup` |
| Use the CPU for this session with the same packages | `./Karaoke.command --cpu` |
| Reinstall packages and verify models | `./Karaoke.command --setup --repair` |
| Verify models and replace missing or damaged files | `.venv/bin/python -m karaoke setup` |

### Windows 10 and 11 x64

The launcher uses Windows PowerShell 5.1 and `curl.exe`. Automatic selection prefers CUDA 12.6 when it finds `nvidia-smi.exe`, then AMD ROCm 10.2.0 on supported discrete Radeon GPUs (`gfx1100`–`gfx1102` and `gfx1200`–`gfx1201`, including RX 7600–7900 and RX 9060–9070), then CPU. GPU acceleration needs a compatible NVIDIA or AMD Radeon Adrenalin driver.

| Task | PowerShell |
| --- | --- |
| Install or check readiness in the console | `.\Karaoke.cmd --setup` |
| Switch to the CPU build | `.\Karaoke.cmd --cpu` |
| Select a supported Radeon, even when NVIDIA is present | `.\Karaoke.cmd --rocm` |
| Verify model checksums and replace missing or damaged files | `.\.venv\Scripts\python.exe -m karaoke setup` |
| Detect hardware again, reinstall packages and verify models | `.\Karaoke.cmd --repair` |

Add `--setup` to any of these launcher options for console-only setup. Windows remembers the installed build after successful setup. To return to automatic selection, use `--repair` without `--cpu` or `--rocm`. You can still pass `-NoGui`, `-Cpu`, `-Rocm` and `-Repair` directly to `setup.ps1`.

The installer selects Radeon packages by PCI device ID. On a PC with integrated and discrete AMD graphics, the app looks for the adapter matching the installed architecture. Check `.tools/setup.log` for detected GPU names. If a stage fails on ROCm it can retry on CPU. Subsequent stages can still use the GPU.

## Files and queues

The desktop app accepts MP3, WAV, FLAC, M4A, OGG, OPUS, AAC and WMA. It reads the artist and title from audio tags or falls back to a filename like `Artist - Title.mp3`.

Select a row to check its lyrics before starting the queue. All songs share the same background, format and destination. If one fails, the queue continues. Select the failed row to see the error. **Cancel** keeps completed songs. Click **Start queue** again to retry unfinished ones.

On GPU systems, multi-song queues run in a single worker process and pipeline AI stages on the GPU alongside MP4 or KYO export on the CPU and hardware video encoder. On CPU-only systems, queues stay strictly sequential so AI inference and rendering do not contend for the same cores.

The default KYO library is the `Library` folder inside the app folder. It scans only the top level. You can also drop a single KYO file onto the app to play it directly. **… → Remove from library** moves the selected file to the Trash or Recycle Bin after confirmation.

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

Each song starts with the backing track. If the KYO includes the original recording, **Vocal level** lets you add vocals in 10% steps. At 0% you hear the backing track, at 50% the two recordings contribute equally, and at 100% you hear the original. **Vocals** starts at 100% the first time you enable it. Switch it off and back on to restore your previous level. **Reset** restores the full vocal level while keeping muted vocals off.

Adjust **Speed** from 0.50× to 1.50× and **Pitch** by up to six semitones in either direction. Each song starts with the default settings.

**MP4** uses H.264 video at 1920 × 1080 and 30 fps with stereo AAC audio. Rendering splits longer videos into parallel frame-exact segments, uses AMD AMF hardware H.264 (`h264_amf`) when available with automatic fallback to `libx264`, and pre-composites the static lyric panel onto single-image backgrounds. Converting a recording directly to MP4 also creates a [project folder](#re-render-a-project). Keep that folder if you want to edit timings or export the uncompressed backing track later.

**Backing track exports** use the original speed and pitch without countdown silence. Choose MP3 at 320 kb/s or copy the existing audio directly as Opus from KYO or WAV from an MP4 project.

**Backgrounds** accept PNG, JPEG, WebP and BMP. A slideshow uses files in the top level of the selected folder in natural filename order. For large folders the app samples evenly, aiming for one photo per eight seconds, up to 128 photos. To control the order, select individual photos and drag them into place in **Edit**.

## Command line

For macOS, use `.venv/bin/python` in place of `.\.venv\Scripts\python.exe` in the Windows examples. Set `KARAOKE_CPU=1` for a single CPU conversion.

```sh
.venv/bin/python -m karaoke convert "Song.mp3" --format kyo --include-vocals --output-dir Library
KARAOKE_CPU=1 .venv/bin/python -m karaoke convert "Song.mp3" --lyrics "Song.lrc"
```

`convert` defaults to MP4 beside the input file. Pass `--lyrics` explicitly to use a text file. For KYO, set `--output-dir` to your library folder and add `--include-vocals` to save the original recording alongside the backing track.

```powershell
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3"
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3" --lyrics "Song.txt" --format kyo --include-vocals --output-dir Library
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3" --language en --label-language en --model small --image "Photos" --output-dir "Videos"
```

Use `--image` once for a folder or repeat it for individual files. To integrate with another app, add `--json-progress` to get one JSON event per line. Send `cancel` through the standard input pipe to stop the job.

### Vocal tracks

MP4 plays the backing track by default. Use `--include-vocals` to add the original recording as a selectable track. To add a guide vocal as well, specify the levels in playback order. The following commands produce three tracks each, with the backing first, a quieter vocal second and the full recording last.

```powershell
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3" --include-vocals=-7.5,0
.\.venv\Scripts\python.exe -m karaoke render "Song (караоке).karaoke" --original "Song.mp3" --include-vocals=-7.5,0
```

Levels range from `-30` to `0` dB. Only the vocal changes level. Duplicate values are skipped. A KYO stores the original once for live mixing, regardless of how many levels you specify.

Include `0` dB for the TV app's vocal control. Some players display the MP4 stream names `KYO Instrumental` and `KYO Original` that identify this pair. A guide vocal alone is a fixed mix.

### Covers, posters and metadata

```powershell
.\.venv\Scripts\python.exe -m karaoke convert "Song.m4a" --background-mode cover --image "Fallback.jpg" --poster-suffix=-poster
.\.venv\Scripts\python.exe -m karaoke render "Song (караоке).karaoke" --metadata-fields title,artist,date,album,genre --metadata "genre=Pop"
```

- **Background.** Set `--background-mode cover` for `convert` or `batch` to use the recording's embedded artwork. The app fits the picture over a blurred background. If there is no artwork, it uses the supplied images or the built-in background. An MP4 project keeps a copy of the cover so you can move the project folder.
- **Poster.** For `convert`, `render` or `batch`, use `--poster-suffix=-poster` to save the opening frame of each MP4 as `Song (караоке)-poster.jpg`. Use `--poster-suffix=` for `Song (караоке).jpg`. If a poster or media filename is taken, all files for that song get the same number. KYO alone produces no poster.
- **Tags.** The default selection is `title,artist,year,album`. Missing names come from a filename in the form `Artist - Title`. You can also select `date` for the full date, `album_artist`, `genre`, `track`, `disc`, `composer` and `comment`. Use `--metadata-fields` with a comma-separated list or `none` to omit tags. Use `--metadata key=value` for each override in `convert` and `render`.
- **Later exports.** Projects and KYO files remember the selected fields, including `none`. Title and artist remain available to the karaoke player. Each optional KYO tag is limited to 512 characters. Use `render --metadata-fields` to change the selection for one export.

### Batch conversion

Use `batch` to process a queue from a JSON manifest. If the source or destination is on a slower disk or network share, use `--staging-dir` or set `"staging_dir"` in the manifest to keep temporary files on a fast local disk. The command-line option takes precedence. For multiple songs on a GPU, the app can copy the next input and save finished songs while working on the current song. See [Batch pipeline and staging](batch-pipeline.md) for details.

```powershell
.\.venv\Scripts\python.exe -m karaoke batch "queue.json" --staging-dir ".tools\staging" --json-progress
```

The manifest must contain a nonempty `items` array. Each song needs a `source` path and an `output_dir`. The optional `index` identifies the song in progress, result and error events. By default, indices start at zero. If one conversion fails, the remaining songs still run.

You can set `background_mode`, `images`, `poster_suffix`, `metadata_fields` and `metadata` at the top of the manifest or per song. Command-line options override manifest defaults. Settings on a song take precedence over both. A song can override individual metadata keys, use `"images": []` to skip the default pictures or use `"poster_suffix": null` to skip the poster.

Set `include_vocals` at the top level or on a song. Use `true` for the original, `false` for backing only or an array like `[-7.5, 0]` for multiple MP4 tracks. A song's `include_vocals` replaces the default vocal settings. To control the two formats separately, set both fields together. For example, `"include_vocals": false, "vocal_tracks": [-7.5, 0]` keeps the KYO backing only and adds two tracks to the MP4. Using `vocal_tracks` alone also includes the original in KYO when no `include_vocals` setting applies and the list is nonempty.

This example creates a KYO with vocals, a two-track MP4 and a JPEG poster from the same recording and LRC file. Both exports share one pass through the models.

```json
{
  "background_mode": "cover",
  "poster_suffix": "-poster",
  "metadata_fields": ["title", "artist", "year", "album", "genre"],
  "items": [
    {
      "source": "Song.wav",
      "lyrics": "Song.lrc",
      "metadata": {"genre": "Pop"},
      "format": "kyo",
      "include_vocals": true,
      "output_dir": "Library",
      "extra_outputs": [{"format": "mp4", "output_dir": "Videos"}]
    }
  ]
}
```

In this mode, the `result` event contains the primary output path. A paired KYO and MP4 export omits the separate `.karaoke` project folder. Export MP4 alone to keep an editable project.

With `--json-progress`, `{"batch_done": true}` marks the end of the queue, including queues with failed songs. Exit code `0` means every song succeeded, `1` indicates a failure and `130` indicates cancellation.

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

Run the suite from the app folder. It selects the tests for your platform and available hardware automatically. The local model check runs when the separator weights are installed. On Windows use PowerShell.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

On macOS, use Terminal. The optional `KARAOKE_TEST_AUDIO=1` check plays digital silence on the default output and checks the clock, seeking and effect changes.

```sh
.venv/bin/python -m unittest discover -s tests -v
KARAOKE_TEST_AUDIO=1 .venv/bin/python -m unittest discover -s tests -p test_coreaudio.py -v
```

Set `KARAOKE_TEST_BOOTSTRAP=1` to include a first-launch check on either platform. It downloads uv and Python into a temporary folder and verifies the options passed to the installer without downloading models.

### Comparing Whisper on Apple Silicon

Run `.venv/bin/python -m tools.benchmark_whisper` with MPS enabled. The [benchmark](../tools/benchmark_whisper.py) uses the Milena, Samantha and Daniel system voices for four short and long Russian and English recordings. It checks where both networks ran and alternates CPU and GPU order. Each pass loads the model once per file with automatic language detection, FP32 and a beam size of five.

The reported medians cover Whisper only, with and without model loading. They exclude speech synthesis, vocal separation, word alignment and export. Word and character error rates ignore case and punctuation and treat Russian **ё** and **е** as equivalent. Singing with backing vocals or reverb can give different results from synthetic speech.
