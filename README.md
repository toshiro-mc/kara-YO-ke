# Kara-YO-ke for Windows and macOS

Turn a recording into karaoke. Kara-YO-ke separates the vocals, transcribes the lyrics and lights up each word as you sing. Practice in the fullscreen player or save a 1080p MP4.

[Download ZIP](https://github.com/toshiro-mc/kara-YO-ke/archive/refs/heads/main.zip) · [Quick start](#quick-start) · [Advanced guide](docs/advanced.md) · [Usage and licenses](#usage-and-licenses)

![The fullscreen player halfway through the word “coffee” in Paper Cup Skyline, with the next two lines and playback controls visible.](docs/screenshots/player.webp)

**Practice a tricky line.** Move the mouse to show the controls. Slow the song down, lower the pitch or switch the original vocals back on. The words stay in sync, and a countdown brings you back in after instrumental breaks.

**Space** to pause or resume · **← / →** to skip five seconds · **Esc** to exit the player

## Quick start

1. Extract the ZIP to a writable folder on **Windows 10 or 11 (x64)** or an **Apple Silicon Mac**. Allow about **20 GB** of free space.
2. Double-click **`Karaoke.cmd`** on Windows or **`Karaoke.command`** on macOS. The first launch installs Python, FFmpeg and the models in the app folder. [Setup help and download sizes](docs/advanced.md#setup-and-troubleshooting)
3. Drop a song onto **Create**. Choose **Karaoke · KYO** and click **Add to library**. When the song is ready, click **Play**.

**Acceleration.** Kara-YO-ke uses Apple Metal, NVIDIA CUDA or AMD ROCm on supported GPUs. You can also [run on the CPU](docs/advanced.md#setup-and-troubleshooting). Intel Macs and Rosetta are unsupported.

**Privacy.** After setup you can work offline. Audio, lyrics and photos stay on your computer. No account or API key is required.

## Create a song

![The Create tab with an MP3 selected, automatic transcription enabled and Include vocals checked for KYO.](docs/screenshots/create.png)

| Choose | What you get |
| --- | --- |
| **Karaoke · KYO** | One portable file with the backing track, timed lyrics and any photos you choose. Keep **Include vocals** checked to switch between the backing track and the original recording. |
| **Video · MP4** | A standalone video with the backing track, countdowns and highlighted lyrics. Click **Create karaoke** to save it beside the song by default. |

- Let the app transcribe the song or use **Add lyrics** to paste the words or open a TXT or LRC file. Include every repeated chorus in order.
- Use **Choose photos** to set a background or create a slideshow.
- Drop several recordings at once and click **Start queue** to convert them together. The app pairs each recording with a matching `.lrc` or `.txt` file, such as `Song.mp3` and `Song.lrc`.

## Find, play and export

![The Library tab with six fictional songs and Paper Cup Skyline by June & the Sundials selected.](docs/screenshots/library.png)

Search **Library** by title or artist. Press **Enter** to play the first match, or click the play button on any row. To move your collection, copy the `.kyo` files to a new folder and select it with **Change**.

Click **↓** beside a song to export a backing track (MP3 or Opus) or a video (MP4). You only need the KYO file. The app reuses the saved lyrics and timing.

## Usage and licenses

**Music rights.** Kara-YO-ke comes without a song catalog. The screenshots use fictional songs and original lyrics. You’re responsible for having the rights to process your files. Before sharing or publicly performing the result, check the permissions for the music, recording, lyrics and images. A KYO file can contain the full original recording.

**Noncommercial use.** The app’s own code is [MIT licensed](LICENSE). Every new conversion uses Meta’s MMS_FA model to time the lyrics. Its weights are licensed under [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/). See [third-party notices](THIRD_PARTY.md) before distributing the app.
