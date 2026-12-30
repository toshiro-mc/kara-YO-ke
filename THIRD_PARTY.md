# Third-party notices and media rights

**The current pipeline is for noncommercial use.** Every conversion uses Meta’s MMS_FA weights to align words with the singing, even when you supply the lyrics. Commercial use would require separate permission for those weights or a replacement for MMS_FA.

## Models

The installer downloads [specific model files](karaoke/models.py) from their publishers. Each model retains its own terms when used locally.

| Model | License and scope |
| --- | --- |
| [Mel-Band RoFormer by Kimberley Jensen](https://huggingface.co/KimberleyJSN/melbandroformer) | The author lists `MelBandRoformer.ckpt` under MIT and [confirmed the license change and permission to redistribute](https://github.com/KimberleyJensen/Mel-Band-Roformer-Vocal-Model/issues/18). Keep the copyright and license notices if you redistribute the weights. This entry refers to the [specific checkpoint used here](https://huggingface.co/KimberleyJSN/melbandroformer/tree/ac9b0614ab3cd7f77219e18ba494dfd93956c348). Other checkpoints may have different terms. |
| [MMS_FA](https://github.com/pytorch/audio/blob/v2.8.0/src/torchaudio/pipelines/_wav2vec2/impl.py#L1569-L1605) by [Meta, Pratap et al.](https://github.com/facebookresearch/fairseq/blob/main/examples/mms/README.md#license) | [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/), for noncommercial use only. When sharing the weights, credit the creators, link to the source and license, retain existing notices and indicate any changes. |
| [Whisper Small and Turbo](https://github.com/openai/whisper/tree/v20250625#license) | OpenAI licenses both the code and the weights under [MIT](https://github.com/openai/whisper/blob/v20250625/LICENSE), © 2022 OpenAI. Keep the copyright and license notices when redistributing them. |

The app implements Mel-Band RoFormer inference in PyTorch. The reference implementation is [BS-RoFormer by Phil Wang (lucidrains)](https://github.com/lucidrains/BS-RoFormer), [MIT licensed](https://github.com/lucidrains/BS-RoFormer/blob/main/LICENSE), © 2023 Phil Wang.

## Publishing the source code

The converter’s own code and installation scripts are [MIT licensed](LICENSE). Third-party software, model weights and media retain their respective licenses. Keep `.tools`, `.venv`, `.venv-rocm`, `.models`, audio recordings, lyrics, photos, videos, `*.kyo` songs and `*.karaoke` project folders out of source archives and commits.

The app uses [uroman 1.3.1.1](https://pypi.org/project/uroman/1.3.1.1/) to romanize lyrics. Preserve the acknowledgment required by its [license](https://github.com/isi-nlp/uroman/blob/master/LICENSE.txt).

> This project uses the universal romanizer software 'uroman' written by Ulf Hermjakob, USC Information Sciences Institute (2015-2020)

Ulf Hermjakob, Jonathan May and Kevin Knight. [Out-of-the-box Universal Romanization Tool uroman](https://aclanthology.org/P18-4003/), ACL 2018.

## Distributing a ready-to-run build

If you distribute installed libraries, executables or a self-contained installer, review the entire bundle, including transitive dependencies. Include the required license texts and copyright notices. The links below alone are insufficient for a binary distribution.

- **Interface and number conversion.** [PySide6 Essentials](https://pypi.org/project/PySide6-Essentials/6.8.3/), [Shiboken6](https://pypi.org/project/shiboken6/6.8.3/) and the Qt modules used here are available under [LGPLv3](https://www.qt.io/development/open-source-lgpl-obligations). [num2words](https://github.com/savoirfairelinux/num2words/blob/v0.5.14/num2words/__init__.py#L5-L9) uses LGPL 2.1 or later. When distributing under the LGPL, provide access to the corresponding library source, including your changes. Allow users to replace the libraries and reverse-engineer the application to debug those changes. Check the licenses of all bundled Qt modules and plugins.
- **Video.** The [imageio-ffmpeg wrapper](https://github.com/imageio/imageio-ffmpeg/blob/v0.6.0/LICENSE) uses BSD-2-Clause. The app runs FFmpeg as a separate process. The Windows x64 wheel for imageio-ffmpeg 0.6.0 includes FFmpeg 7.1 built with `libx264`, `--enable-gpl` and `--enable-version3` ([FFmpeg license details](https://github.com/FFmpeg/FFmpeg/blob/n7.1/LICENSE.md)). Running `ffmpeg -L` on this binary reports GPLv3 or later. If you distribute the binary, make the complete corresponding source for that exact build available, including build scripts, as described in [GPLv3 § 6](https://github.com/FFmpeg/FFmpeg/blob/n7.1/COPYING.GPLv3#L217-L274).
- **Runtime.** Review the notices for [Python](https://docs.python.org/3.11/license.html), [uv](https://github.com/astral-sh/uv#license) (MIT or Apache-2.0), [PyTorch](https://github.com/pytorch/pytorch/blob/v2.8.0/LICENSE) and [NumPy](https://github.com/numpy/numpy/blob/v1.26.4/LICENSE.txt) (BSD-3-Clause), [TorchAudio](https://github.com/pytorch/audio/blob/v2.8.0/LICENSE) (BSD-2-Clause), and [Pillow](https://pillow.readthedocs.io/en/stable/about.html#license) (MIT-CMU). Review [NVIDIA’s terms](https://docs.nvidia.com/cuda/archive/12.6.3/eula/index.html) separately for CUDA builds.

The Apple Silicon wheel includes a separate FFmpeg 7.1 build with `libx264`, `libass` and `--enable-gpl`. Its `ffmpeg -L` reports GPLv2 or later. The macOS player uses FFmpeg’s `asetrate`, `aresample` and `atempo` filters for pitch and speed and sends PCM to Core Audio. Windows uses the Rubber Band filter and WinMM. Both platforms use the bundled FFmpeg to decode Opus.

The [Windows Radeon packages](karaoke/runtime.py) use [Python 3.12](https://docs.python.org/3.12/license.html), [PyTorch 2.9.1](https://github.com/pytorch/pytorch/blob/v2.9.1/LICENSE), [TorchAudio 2.9.1](https://github.com/pytorch/audio/blob/v2.9.1/LICENSE) and [AMD ROCm 7.2.1](https://repo.radeon.com/rocm/windows/rocm-rel-7.2.1/). Review the notices included in the AMD SDK and library packages before distributing a bundle.

## Sharing a video, KYO file or backing track

Software and model licenses do not grant rights to the music, recording, lyrics or images. Check your rights to each before sharing the result. FFmpeg’s [GPL](https://github.com/FFmpeg/FFmpeg/blob/n7.1/COPYING.GPLv3#L138-L145) does not automatically apply to the MP4. The app renders lyrics into video frames without embedding or redistributing system font files.
