# kara-YO-ke for Windows

Turn a song with vocals into a karaoke video with an instrumental backing track, a countdown and lyrics that light up as you sing. The desktop app runs locally. No API key or Codex subscription is required.

> **Noncommercial use.** The app uses Meta’s MMS model to time the lyrics. Its weights are licensed under [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/). The project’s own code is [MIT licensed](LICENSE). See [third-party notices](THIRD_PARTY.md) before using or distributing the software.

## Quick start

1. Download the ZIP from GitHub and extract it, or clone the repository. Use a writable local folder on Windows 10 or 11 x64. Allow about 20 GB of free space for [setup](#installation).
2. Double-click **Karaoke.cmd**. The first launch downloads and verifies the required software and models, then opens the app.
3. Drop a song into the window or click **Choose file**. The app accepts MP3, WAV, FLAC, M4A, OGG, OPUS, AAC and WMA.
4. Optionally, choose **Add lyrics** to paste the lyrics or open a TXT file. Without lyrics, the app detects the song language and transcribes the vocals with Whisper Turbo. In **Settings** you can select the language manually or use Whisper Small to reduce memory use.
5. Check **Video label language** on the main screen. The preview shows the two headings that appear above the timer. Choose English for **Intro** and **Instrumental break**, or Russian for **Вступление** and **Проигрыш**. This choice leaves your lyrics, title and artist unchanged.
6. To customize the background, click **Choose photos** and select PNG, JPEG, WebP or BMP images. Drag to reorder them. The app center-crops each image to 16∶9, darkens it for readability and crossfades between images at regular intervals. Remove all photos to return to the built-in background.
7. Click **Create karaoke**. By default, the app saves the MP4 next to the song. If a file already exists, it adds a number to the new filename.

On first launch, the interface and video labels both use Russian if the Windows display language is Russian. Otherwise both use English. The **EN / RU** selector next to **Settings** changes only the interface. Use **Settings → Song language** to select the language of the recording.

The app remembers all three language choices, the transcription model, the background images in order and your chosen output folder in `.tools/settings.json`. The song and lyrics start empty each time. Click the reset arrow beside **Change** to save videos next to the song again. On startup, the app skips missing images and falls back to the song’s folder if the selected folder is unavailable.

## What appears in the video

The output is a **1920 × 1080 MP4 at 30 fps** with H.264 video and stereo AAC audio.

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
```

Rendering uses the project's saved `label_language`. Older projects without this field use the current video label preference. Pass `--label-language en` or `--label-language ru` to override it for one video without modifying the project.

Keep the original images at their saved paths, pass one `--image "path"` per replacement, or use `--default-background` for the built-in background.

## Command line

After setup, run these commands from the app folder. The CLI uses a TXT file only when you specify `--lyrics`.

```powershell
.\.venv\Scripts\python.exe -m karaoke convert "Song.mp3"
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
