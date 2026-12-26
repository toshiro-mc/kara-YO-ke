# Kara-YO-ke for Windows

Turn a song with vocals into an MP4 video or a compact KYO file for the built-in fullscreen karaoke player. Both include an instrumental backing track, countdowns and lyrics that light up as you sing. The Windows app runs locally. No API key or Codex subscription is required.

> **Noncommercial use.** The app uses Meta’s MMS model to time the lyrics. Its weights are licensed under [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/). The project’s own code is [MIT licensed](LICENSE). See [third-party notices](THIRD_PARTY.md) before using or distributing the software.

## Quick start

1. Download the ZIP from GitHub and extract it, or clone the repository. Use a writable local folder on Windows 10 or 11 x64. Allow about 20 GB of free space for [setup](#installation).
2. Double-click **Karaoke.cmd**. The first launch downloads and verifies the required software and models, then opens the app.
3. Drop one or more songs into the window or click **Choose files**. The app accepts MP3, WAV, FLAC, M4A, OGG, OPUS, AAC and WMA.
4. Optionally, choose **Add lyrics** to paste the lyrics or open a TXT file. Without lyrics, the app detects the song language and transcribes the vocals with Whisper Turbo. In **Settings** you can select the language manually or use Whisper Small to reduce memory use.
5. Choose **Video · MP4** or **Karaoke · KYO** under **Format**. Check the label language on the main screen. The preview shows the two headings that appear above the timer. Choose English for **Intro** and **Instrumental break**, or Russian for **Вступление** and **Проигрыш**. This choice leaves your lyrics, title and artist unchanged.
6. Click **Choose photos** to select individual PNG, JPEG, WebP or BMP images, or use the folder button beside it to choose a slideshow folder. The app fits each photo into a 1920 × 1080 canvas without stretching or cropping it. A blurred copy fills any margins. Photos crossfade at regular intervals. A translucent black panel behind the lyrics keeps them readable.
7. Click **Create karaoke** to save an MP4 next to the song, or **Add to library** to create a KYO file in your library. If a file already exists, the app adds a number to the new filename.

On first launch, the interface and video labels both use Russian if the Windows display language is Russian. Otherwise both use English. The **EN / RU** selector next to **Settings** changes only the interface. Use **Settings → Song language** to select the language of the recording.

The app remembers all three language choices, the transcription model, the background selection, the format, the **Include vocals** setting and the two separate output folders in `.tools/settings.json`. The songs and lyrics start empty each time. The reset arrow beside **Change** restores the default folder for the selected format. On startup, missing images are skipped and unavailable folders revert to their defaults.

## Converting several songs

Select multiple files at once, drag them in together or use **+** to add to your selection. Each song gets its own matching TXT file if available. Select a row to check or edit its lyrics. If no lyrics are supplied, Whisper transcribes that track. Background, language, format and destination settings apply to the queue.

Click **Start queue**. The app processes one recording at a time. The purple bar and the percentage in the window title track the entire queue, weighting each song equally. The lower bar shows the current song and processing stage. A failed track is marked in the list and the remaining tracks continue. Select a failed row to see the error. **Cancel** stops the current conversion and leaves completed files intact. Start the queue again to process unfinished tracks. Select a completed row to open its result.

You can also drop a photo folder onto the window. The converter reads the top level in natural filename order at the start of each conversion. For a large collection it samples evenly across the folder, aiming for about one image per eight seconds with a maximum of 128. For a specific sequence, select individual photos and drag them into order in **Edit**. Clear the selection to restore the built-in background.

## Library and fullscreen player

Open **Library** to browse the `.kyo` files in a single folder. The default is `Library` inside the app folder. Choose **Change** to use an existing collection. Copying a KYO file into this folder is enough to add a song. The app scans the top level and reads only the file manifests for search.

- Click **Add** to choose a recording and switch to KYO creation. When ready, click **Play** or find the song in **Library**.
- Search by artist, title or filename. Click the play button on a row or press **Enter** in the search box for the first match. Playback opens fullscreen. You can also drop a single KYO file onto the app to play it directly.
- Move the mouse to show the controls. Click the lyrics or press **Space** to pause or resume. Use the seek bar or press **←** and **→** to jump five seconds. **Esc** returns to the previous screen.
- New KYO conversions have **Include vocals** enabled by default. This saves a second audio track and increases the file size. Playback starts with the backing track. Use **Vocals** to switch to the original recording and back at the current position. Speed, pitch and tone apply to both tracks. Older files and compact files without the original still play, with the switch hidden.
- Use **… → Remove from library** to move the selected KYO file to the Recycle Bin after confirmation. The original source files and separate exports stay in place.
- Adjust **Speed** from 0.50× to 1.50× in 0.05× steps and **Pitch** by up to six semitones in either direction. **Tone** tilts the bass and treble from warm to bright. Click the reset arrow to restore all three. Each song starts at its original settings. The current audio keeps playing while the next settings load. A short crossfade applies the change, and the lyrics follow the speed you hear.

The experimental player targets **60 fps**. It draws the lyrics from the Windows audio device's playback position. Display refresh rate and system load affect the actual frame rate. Audio plays through the default Windows output device. Playback uses the FFmpeg binary already installed with the app.

### Export a backing track or video

Click the **↓** button beside **Play** in the library or beside **Show in folder** after conversion. Both options use the backing track at its original speed, pitch and tone, independent of player settings.

- **Backing track only** saves **MP3 at 320 kb/s** by default, without the extra countdown silence. For a direct copy choose **Opus** for a KYO file or **WAV** for an MP4 project. The WAV comes from the adjacent `.karaoke` folder.
- **MP4 video** renders a standalone video with timed lyrics, countdowns and the embedded backgrounds. Rendering runs locally from the KYO file, without the original files or another model pass. Watch the progress bar or cancel the export at the bottom of the window. If the selected result is already an MP4, this option saves a copy.

### What's inside a KYO file

A KYO file is a self-contained ZIP archive with a small `manifest.json` (format version 1), timed words in `lyrics.json`, an Ogg Opus instrumental at 48 kHz stereo targeting 192 kb/s, optional `original.opus` with the full recording, and optional fitted JPEG slides. The player supplies the default background, opening silence and animated layout. The app extracts media into a temporary directory for playback and removes it on exit. Only one KYO file is saved, with no separate WAV or project folder. Use MP4 generation if you also want a project with an uncompressed backing track.

KYO supports recordings up to two hours, 20,000 words and 128 photos, with a maximum package size of 256 MiB. To create a KYO from an existing MP4 project, see [Re-render a project](#re-render-a-project).

## What appears on screen

The MP4 option produces a **1920 × 1080 video at 30 fps** with H.264 video and stereo AAC audio. Both formats follow the same timing rules.

- **Opening.** The title and artist appear for five seconds. The app reads audio tags and falls back to filenames such as `Artist - Title.mp3`. Four seconds before the first word, the lyrics appear with a countdown from 4 to 1.
- **Long intros.** If there is at least one full second between the title and the countdown, a progress bar starts filling at the five-second mark. A timer shows the time left until the first word. If less than a second is available, the title stays visible until the countdown.
- **Short intros.** If the first word starts less than nine seconds into the recording, the app adds just enough silence at the beginning to fit the title and countdown. A first word at 1.5 seconds needs 7.5 seconds of silence.
- **Lyrics.** Four fixed rows keep the text at a consistent size. Sing the top two rows, then the bottom two. As you start the bottom pair, the top pair updates with the next lines, and vice versa. White words turn amber in time with the vocals. The highlight pauses between words and stays on completed lines until they change.
- **Overall progress.** A thin bar along the bottom edge fills from left to right over the entire video, including any added silence and the outro. A dark border keeps it visible over changing backgrounds. It has no text or numbers.
- **Instrumental breaks.** When the gap between the end of one word and the start of the next exceeds 15 seconds, a filling progress bar and a timer show how much of the break remains. With four seconds left, the next lyrics appear and the 4, 3, 2, 1 countdown cues your return.

## Lyrics and timing

- For `Song.mp3`, the desktop app looks for `Song.txt` in the same folder. It also picks up `lyrics.txt` if the folder contains only one song. To use automatic transcription instead, choose **Edit → Clear → Done**. The original TXT stays intact.
- Use the lyrics for the exact recording. Include every repeat in performance order. You can keep section headings such as `[Verse 2]` and `[Chorus]:`. Keep your line breaks. The app splits long lines as needed. Supported encodings are UTF-8, Windows-1251 and UTF-16 with a byte order mark.
- Write a continuous sung vowel as `Oh-oh-oh` without spaces to highlight it in one sweep. For separate attacks, use `Oh oh oh`. Spell sustained words normally. The app estimates their duration from the voice, so adding letters does not set the length of a note.
- Supplied lyrics keep your wording. Missing choruses, extra lines and alternate arrangements can throw off timing. Automatic transcription may miss rapid phrases, names, overlapping voices or repeated words. Vocal separation can leave some reverb and backing vocals in the instrumental. Word boundaries are estimates and may be off by several frames.

## Re-render a project

The MP4 plays on its own. The adjacent `*.karaoke` folder lets you render it again without running the models. It contains `instrumental.wav` without the added silence, and `project.json` with the title, artist, video label language, image paths and timed words.

For an older project, re-rendering adds the new title card and break timers while keeping the existing backing track and timings. To separate the vocals again with Mel-Band RoFormer, convert the original song.

There is no built-in timing editor yet. To make manual adjustments, back up `project.json` and edit `start_ms` and `end_ms` in its `words` array. Use milliseconds from the start of the original recording. Keep words in order without overlaps. The `line_end` flag marks the end of a lyric line. Rendering recalculates the silence, title, countdowns and instrumental breaks.

Open PowerShell in the app folder and substitute your project folder or `project.json` path.

```powershell
.\.venv\Scripts\python.exe -m karaoke render "My Project.karaoke"
.\.venv\Scripts\python.exe -m karaoke render "My Project.karaoke" --label-language en
.\.venv\Scripts\python.exe -m karaoke render "My Project.karaoke" --format kyo --output-dir Library
.\.venv\Scripts\python.exe -m karaoke render "My Project.karaoke" --format kyo --original "Song.mp3" --output-dir Library
```

Rendering uses the project's saved `label_language`. Older projects without this field use the current video label preference. Pass `--label-language en` or `--label-language ru` to override it for one video without modifying the project.

Keep the original images at their saved paths, pass one `--image "path"` per replacement, or use `--default-background` for the built-in background.

## Command line

After setup, run these commands from the app folder. The CLI defaults to MP4, reads a TXT file only when you specify `--lyrics`, and saves beside the input unless you supply `--output-dir`. For KYO, point it at the folder you use in **Library**. In the CLI, including vocals is opt-in. When rebuilding a project, supply the exact original recording for the lyrics to stay aligned.

```powershell
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3"
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3" --lyrics "Song.txt" --format kyo --output-dir Library
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3" --format kyo --include-vocals --image "Photos" --output-dir Library
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3" --lyrics "Song.txt" --image "1.jpg" --image "2.jpg" --output-dir "Videos"
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3" --language en --label-language ru --model turbo
```

For integration with another interface, use `--json-progress` and send `cancel` on standard input to stop a job. Run the test suite with `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`.

## Installation

The launcher uses Windows PowerShell 5.1 and `curl.exe` on Windows 10 or 11 x64. Choose a short, writable local path. Leave about 20 GB free on the app drive, plus room for your music and videos. You can use the app without installing Python, FFmpeg or the CUDA Toolkit system-wide.

1. Launch **Karaoke.cmd**. If Windows blocks `setup.ps1` from a downloaded ZIP, check the source and inspect the script. For a trusted copy, select [Unblock in the file properties](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.utility/unblock-file?view=powershell-5.1).
2. The console shows download progress for uv and Python 3.11.18. A setup window then shows the current step and overall progress as the installer downloads the libraries, FFmpeg and four models, including both versions of Whisper. Expect about 5.2 GB of downloads for CPU or 7.5 GB for NVIDIA.
3. Wait for the app to open. If the connection drops, run **Karaoke.cmd** again. The installer can resume model and PyTorch downloads when the server supports it. It verifies SHA-256 checksums for uv, the PyTorch packages and the model files. Other package versions are pinned in [requirements.txt](requirements.txt).

The installer looks for `nvidia-smi.exe` to select the CUDA 12.6 build of PyTorch. GPU acceleration needs a compatible NVIDIA driver. If CUDA is unavailable, the app runs more slowly on the CPU.

The app keeps its runtime and models in `.tools`, `.venv` and `.models`. After setup, conversion works offline. Songs, images and lyrics stay on your computer. You will need internet access to download missing or updated components. To move to a new computer, copy the source files and optionally `.models`. Run setup in the final folder because the Python environment contains absolute paths.

### Check or repair an installation

Run any of these commands from PowerShell in the app folder.

| Task | Command |
| --- | --- |
| Install or check readiness without opening a window | `.\Karaoke.cmd --setup` |
| Select the CPU build | `powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\setup.ps1 -Cpu` |
| Verify all model checksums | `.\.venv\Scripts\python.exe -m karaoke setup` |
| Reinstall packages, detect the build automatically and verify the models | `powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\setup.ps1 -Repair` |

Add `-NoGui` to `setup.ps1` for console-only setup. Package installation and runtime checks are logged in `.tools\setup.log`. Review the log for local paths before sharing it.

## Models

[Mel-Band RoFormer](https://huggingface.co/KimberleyJSN/melbandroformer) separates the vocals from the backing track. [Whisper](https://github.com/openai/whisper) transcribes the isolated voice when you have no lyrics. [MMS_FA and CTC forced alignment](https://docs.pytorch.org/audio/2.8.0/tutorials/forced_alignment_for_multilingual_data_tutorial.html) match the text to the vocal track. The app analyzes the voice at two time scales and estimates word boundaries on a 20 ms grid.

See [third-party notices](THIRD_PARTY.md) for model and software licenses, including uroman, Qt and FFmpeg. Before sharing videos, check your rights to the music, recording, lyrics and images.
