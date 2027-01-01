# Batch Pipeline and Staging Architecture

[Back to the advanced guide](advanced.md) · [Back to the README](../README.md)

When converting multiple songs in one process (`python -m karaoke batch`), Kara-YO-ke adapts its execution topology to the available hardware and whether `--staging-dir` is specified.

## 1. Single-track staging flow (degenerate 1-file case)

With `--staging-dir` pointed at a fast local SSD while sources and outputs live on an HDD or network share (NAS / SMB), a single track moves through four isolated stages:

```text
+-----------------------+     +-----------------------+     +-----------------------+     +-----------------------+
|   Lane 0: Prefetch    |     |    Lane 1: GPU AI     |     | Lane 2: CPU+VCN Exp.  |     |    Lane 3: Publish    |
+-----------------------+     +-----------------------+     +-----------------------+     +-----------------------+
| NAS / HDD  --->  SSD  | --> | RoFormer + MMS_FA     | --> | pack(.kyo) +          | --> | SSD  --->  NAS / HDD  |
| 1 network read:       |     | (reads only from      |     | render(.mp4)          |     | sequential 4 MiB      |
| source + .lrc / .txt  |     |  local SSD work/)     |     | (local SSD work/)     |     | .part -> rename (ACL) |
+-----------------------+     +-----------------------+     +-----------------------+     +-----------------------+
```

- Source audio (and optional `.lrc` / `.txt`) is copied to local SSD **once** per track, even when `--include-vocals` needs the original audio both for `decode()` (Lane 1) and for `pack()` (Lane 2).
- Intermediate files (`instrumental.wav`, parallel FFmpeg segments, logs) stay on the local SSD and never generate random seeks over SMB or on an HDD.
- The app copies finished files into temporary `.part` directories on each destination volume before publishing the first result. Each file inherits the destination permissions. If a name is taken during the copy, the app preserves the existing file and reports an error for that song.
- If publication fails or is cancelled, the app tries to remove its own new files. On a disconnected share or a filesystem without reliable file identifiers, check the destination before retrying. On POSIX systems the destination filesystem must support hard links.

## 2. Multi-track parallel timeline (GPU + `--staging-dir`)

Across a multi-song queue on a GPU machine, all four lanes run concurrently on separate bounded queues (`prefetch maxsize=1`, `export maxsize=1`, `publish maxsize=2`), overlapping network I/O, GPU compute, and CPU/VCN encoding:

```text
Time ------------------------------------------------------------------------------------------------>

                        +----+              +----+              +----+              +----+
Lane 0: Prefetch        | T1 |              | T2 |              | T3 |              | T4 |
(SMB -> SSD)            +----+              +----+              +----+              +----+
                             +-------------------+-------------------+-------------------+
Lane 1: GPU AI               |    Track 1 AI     |    Track 2 AI     |    Track 3 AI     |
(ROCm / CUDA)                +-------------------+-------------------+-------------------+
                                                 +-----------------+ +-----------------+
Lane 2: CPU+VCN Export                           | Track 1 KYO+MP4 | | Track 2 KYO+MP4 |
(pack + parallel AMF)                            +-----------------+ +-----------------+
                                                                   +----+              +----+
Lane 3: Publish                                                    | T1 |              | T2 |
(SSD -> SMB)                                                       +----+              +----+
```

- While **Track 3** runs AI inference on the GPU (Lane 1), **Track 4** is already prefetched onto the SSD (Lane 0), **Track 2** is packing `.kyo` and rendering `.mp4` on CPU + VCN (Lane 2), and **Track 1** is sequentially written to the NAS (Lane 3).
- Keeping all songs in one process also avoids repeating PyTorch/ROCm/MIOpen cold startup on every track.
- Bounded queue sizes cap local SSD staging usage to a few active workspaces at a time, and every workspace is deleted immediately after Lane 3 publishes it (or on cancel/error).

## 3. Modes without `--staging-dir` and CPU-only mode

- **GPU mode without `--staging-dir` (default):** runs a 2-lane pipeline (`GPU AI` ∥ `CPU/VCN Export`) directly in each item's `output_dir`, with no extra prefetch or publish threads.
- **CPU-only mode (`device == "cpu"` or a single track):** always stays strictly sequential—one track completes end-to-end before the next begins—so CPU AI inference and multi-worker FFmpeg rendering never contend for the same cores.

```text
CPU-only mode (strictly sequential):

+---------------------------------------+     +---------------------------------------+
| Track 1: AI  ->  Export  ->  Publish  | --> | Track 2: AI  ->  Export  ->  Publish  |
+---------------------------------------+     +---------------------------------------+
```
