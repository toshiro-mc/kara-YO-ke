"""Exercise device selection and retries without downloaded weights."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, call, patch

import numpy as np

from karaoke import alignment, install, pipeline, recognition
from karaoke.timeline import Word


class CudaOutOfMemory(RuntimeError):
    pass


class DeviceTests(unittest.TestCase):
    def setUp(self):
        self.torch = Mock()
        self.torch.get_num_threads.return_value = 6
        self.torch.version.hip = None
        self.torch.cuda.OutOfMemoryError = CudaOutOfMemory
        self.enterContext(patch.dict(sys.modules, torch=self.torch))
        self.enterContext(patch.object(recognition, "fix_linear_bias"))
        self.enterContext(patch.object(pipeline.gc, "collect"))

    def test_apple_silicon_auto_and_cpu_override(self):
        self.enterContext(patch.object(sys, "platform", "darwin"))
        self.enterContext(patch.object(pipeline.platform, "machine", return_value="arm64"))
        self.enterContext(patch.dict(os.environ, KARAOKE_CPU="0"))
        self.torch.backends.mps.is_available.return_value = False
        self.assertEqual(pipeline._device(), "cpu")
        self.torch.backends.mps.is_available.return_value = True
        self.assertEqual(pipeline._device(), "mps")
        os.environ["KARAOKE_CPU"] = "1"
        self.assertEqual(pipeline._device(), "cpu")
        self.torch.cuda.is_available.assert_not_called()

    def test_windows_uses_cuda_when_present(self):
        with patch.object(sys, "platform", "win32"):
            for available, expected in ((True, "cuda"), (False, "cpu")):
                self.torch.cuda.is_available.return_value = available
                self.assertEqual(pipeline._device(), expected)
        self.torch.backends.mps.is_available.assert_not_called()
        self.torch.cuda.device_count.assert_not_called()

    def test_rocm_selects_discrete_radeon_and_uses_cuda_api(self):
        self.enterContext(patch.object(sys, "platform", "win32"))
        ready = self.enterContext(patch.object(install, "READY"))
        ready.read_text.side_effect = FileNotFoundError()
        self.torch.version.hip = install.ROCM_VERSION
        cuda = self.torch.cuda
        cuda.is_available.return_value = True
        cuda.device_count.return_value = 2
        integrated = SimpleNamespace(name="AMD Radeon Graphics", gcnArchName="gfx1036")
        for gpu in (SimpleNamespace(name="AMD Radeon Graphics", gcnArchName="gfx1201:sramecc-:xnack-"),
                    SimpleNamespace(name="AMD Radeon RX 9070 XT"),
                    SimpleNamespace(name="AMD Radeon AI PRO R9700")):
            with self.subTest(gpu=gpu):
                cuda.set_device.reset_mock()
                cuda.get_device_properties.side_effect = [integrated, gpu]
                self.assertEqual(pipeline._device(), "cuda")
                cuda.set_device.assert_called_once_with(1)
        cuda.set_device.reset_mock()
        cuda.get_device_properties.side_effect = [integrated, integrated]
        self.assertEqual(pipeline._device(), "cuda")
        cuda.set_device.assert_not_called()
        cuda.get_device_properties.side_effect = RuntimeError("HIP initialization failed")
        self.assertEqual(pipeline._device(), "cpu")

    def test_rocm_prioritizes_installed_architecture_over_first_supported_card(self):
        self.enterContext(patch.object(sys, "platform", "win32"))
        ready = self.enterContext(patch.object(install, "READY"))
        ready.read_text.return_value = '{"variant": "rocm-gfx1102"}'
        self.torch.version.hip = install.ROCM_VERSION
        cuda = self.torch.cuda
        cuda.is_available.return_value = True
        cuda.device_count.return_value = 2
        first = SimpleNamespace(name="AMD Radeon RX 9070 XT", gcnArchName="gfx1201")
        for gpu in (SimpleNamespace(name="AMD Radeon Graphics", gcnArchName="gfx1102:xnack-"),
                    SimpleNamespace(name="AMD Radeon RX 7600 XT"),
                    SimpleNamespace(name="AMD Radeon RX 7700S")):
            with self.subTest(gpu=gpu):
                cuda.set_device.reset_mock()
                cuda.get_device_properties.side_effect = [first, gpu]
                self.assertEqual(pipeline._device(), "cuda")
                cuda.set_device.assert_called_once_with(1)
        cuda.set_device.reset_mock()
        cuda.get_device_properties.side_effect = [first, SimpleNamespace(gcnArchName="gfx1036")]
        self.assertEqual(pipeline._device(), "cpu")
        cuda.set_device.assert_not_called()

    def test_rocm_handles_changed_or_unreadable_adapters(self):
        self.enterContext(patch.object(sys, "platform", "win32"))
        self.enterContext(patch.object(install, "saved_state", return_value={"variant": "rocm-gfx1102"}))
        self.torch.version.hip = install.ROCM_VERSION
        cuda = self.torch.cuda
        cuda.is_available.return_value = True
        cuda.device_count.return_value = 1
        for arch, expected in (("gfx1036", "cpu"), ("gfx1201", "cpu"), ("gfx1102", "cuda")):
            cuda.get_device_properties.return_value = SimpleNamespace(gcnArchName=arch)
            self.assertEqual(pipeline._device(), expected)
        cuda.set_device.assert_not_called()
        cuda.device_count.return_value = 2
        cuda.get_device_properties.side_effect = [RuntimeError("Adapter unavailable"),
                                                  SimpleNamespace(gcnArchName="gfx1102")]
        self.assertEqual(pipeline._device(), "cuda")
        cuda.set_device.assert_called_once_with(1)

    def test_rocm_runtime_failure_retries_only_the_failing_stage_on_cpu(self):
        self.torch.version.hip = install.ROCM_VERSION
        progress = Mock()
        task = Mock(side_effect=[RuntimeError("hipFFT error"), "ok", "ok"])
        for _ in range(2):
            self.assertEqual(pipeline._run_stage(task, "cuda", progress, 3, 20, "test"), "ok")
        self.assertEqual([c.args[0] for c in task.call_args_list], ["cuda", "cpu", "cuda"])
        self.assertEqual(progress.call_args_list, [call(3, "test · ROCm"), call(3, "test · CPU"),
                                                   call(3, "test · ROCm")])

    def test_rocm_whisper_uses_fp16_and_reloads_fp32_on_cpu_retry(self):
        self.torch.version.hip = install.ROCM_VERSION
        whisper = Mock()
        gpu, cpu = Mock(), Mock()
        whisper.load_model.side_effect = [gpu, cpu]
        gpu.transcribe.side_effect = NotImplementedError("Unsupported HIP kernel")
        cpu.transcribe.return_value = {
            "language": "en",
            "segments": [{"text": "Hi", "avg_logprob": 0.0, "compression_ratio": 1.0}],
        }
        voice = np.ones(8000, dtype=np.float32)

        def transcribe(device, notify):
            return pipeline.recognize(voice, "small", Path("test"), "en", device, notify)

        with patch.dict(sys.modules, whisper=whisper):
            pipeline._run_stage(transcribe, "cuda", Mock(), 20, 42, "test")
        self.assertEqual([c.kwargs["device"] for c in whisper.load_model.call_args_list], ["cuda", "cpu"])
        self.assertTrue(gpu.transcribe.call_args.kwargs["fp16"])
        self.assertFalse(cpu.transcribe.call_args.kwargs["fp16"])
        whisper.model.disable_sdpa.assert_not_called()
        for model in (gpu, cpu):
            model.encoder.to.assert_not_called()
            model.decoder.to.assert_not_called()

    def test_whisper_text_only_retry_keeps_device_and_precision(self):
        for device in ("cuda", "cpu", "mps"):
            whisper = MagicMock()
            model = whisper.load_model.return_value
            model.transcribe.return_value = {"language": "en", "segments": []}
            model.decode.return_value = SimpleNamespace(
                text="Try again", compression_ratio=1.0, no_speech_prob=0.1,
            )
            with self.subTest(device=device), patch.dict(sys.modules, whisper=whisper):
                sections, lang = pipeline.recognize(
                    np.ones(16000), "small", Path("test"), "auto", device, Mock(),
                )
                self.assertEqual(lang, "en")
                self.assertEqual([w.text for w in sections[0][2]], ["Try", "again"])
                self.assertEqual(model.transcribe.call_args.kwargs["fp16"], device == "cuda")
                whisper.log_mel_spectrogram.return_value.to.assert_called_once_with(device)
                whisper.DecodingOptions.assert_called_once_with(
                    language="en", beam_size=5, without_timestamps=True, fp16=device == "cuda",
                )
                if device != "mps":
                    whisper.load_model.assert_called_once_with("small", device=device, download_root="test")
                    whisper.model.disable_sdpa.assert_not_called()
                    model.decoder.register_forward_pre_hook.assert_not_called()

    def test_mps_whisper_failure_restores_attention_and_reloads_on_cpu(self):
        whisper = MagicMock()
        gpu, cpu = Mock(), Mock()
        whisper.load_model.side_effect = [gpu, cpu]
        attention = whisper.model.disable_sdpa.return_value
        gpu.transcribe.side_effect = RuntimeError("MPS out of memory")
        cpu.transcribe.return_value = {
            "language": "en",
            "segments": [{"text": "Hi", "avg_logprob": 0.0, "compression_ratio": 1.0}],
        }

        def transcribe(device, notify):
            if device == "cpu":
                attention.__exit__.assert_called_once()
            return pipeline.recognize(np.ones(8000), "turbo", Path("test"), "auto", device, notify)

        with patch.dict(sys.modules, whisper=whisper):
            sections, lang = pipeline._run_stage(transcribe, "mps", Mock(), 20, 42, "test")
        self.assertEqual((sections[0][2][0].text, lang), ("Hi", "en"))
        self.assertEqual(whisper.load_model.call_args_list,
                         [call("turbo", device="cpu", download_root="test")] * 2)
        gpu.to.assert_not_called()
        attention.__enter__.assert_called_once()
        for network in (gpu.encoder, gpu.decoder):
            network.to.assert_called_once_with("mps")
        for model in (gpu, cpu):
            self.assertFalse(model.transcribe.call_args.kwargs["fp16"])
        cpu.encoder.to.assert_not_called()
        cpu.decoder.to.assert_not_called()

    def test_all_three_stages_use_the_selected_device(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "input.wav"
        path.touch()
        mix = np.zeros((2, pipeline.RATE), dtype=np.float32)
        self.enterContext(patch.object(pipeline, "read_tags", return_value={}))
        self.enterContext(patch.object(pipeline, "decode", return_value=mix))
        self.enterContext(patch.object(pipeline.models, "ensure"))
        self.enterContext(patch.object(pipeline, "mono16", return_value=np.zeros(16000)))
        self.enterContext(patch.object(pipeline, "_export"))
        split = self.enterContext(patch.object(pipeline, "separate", return_value=(mix, mix)))
        transcribe = self.enterContext(patch.object(pipeline, "recognize", return_value=([], "en")))
        align = self.enterContext(patch.object(pipeline, "align", return_value=[Word("Hi", 0, 100)]))
        for device in ("mps", "cuda", "cpu"):
            with self.subTest(device=device), patch.object(pipeline, "_device", return_value=device):
                pipeline.convert(path, root, None, [], "en", "small", lambda *_: None)
                self.assertEqual(split.call_args.args[1], device)
                self.assertEqual(transcribe.call_args.args[4], device)
                self.assertEqual(align.call_args.args[3], device)

    def test_gpu_fallback_releases_cache_and_reports_cpu(self):
        for device, error in (("cuda", CudaOutOfMemory()), ("mps", NotImplementedError()),
                              ("mps", RuntimeError("MPS backend out of memory"))):
            with self.subTest(device=device, error=error):
                cache = getattr(self.torch, device).empty_cache
                cache.reset_mock()
                progress = Mock()

                def task(current, track):
                    if current == device:
                        raise error
                    cache.assert_called_once_with()
                    track(1)
                    return current

                self.assertEqual(pipeline._run_stage(task, device, progress, 3, 20, "test"), "cpu")
                first = "test · MPS" if device == "mps" else "test"
                self.assertEqual(progress.call_args_list, [call(3, first), call(3, "test · CPU"),
                                                           call(20, "test · CPU")])

    def test_do_not_retry_cancelled_bad_input_or_cpu_failures(self):
        for device, error in (("mps", KeyboardInterrupt()), ("mps", ValueError()),
                              ("cuda", RuntimeError()), ("cpu", RuntimeError())):
            with self.subTest(device=device, error=error):
                task = Mock(side_effect=error)
                with self.assertRaises(type(error)):
                    pipeline._run_stage(task, device, Mock(), 3, 20, "test")
                task.assert_called_once()


class AlignmentDeviceTests(unittest.TestCase):
    def test_nonfinite_mms_scores_retry_before_alignment(self):
        import torch
        from torchaudio import pipelines

        voice = np.ones(3200, dtype=np.float32)
        good = torch.zeros(1, 10, 4)
        for device, invalid in (("mps", float("nan")), ("cuda", float("inf"))):
            with (
                self.subTest(device=device),
                patch.object(pipelines, "MMS_FA") as bundle,
                patch.object(alignment, "fix_linear_bias"),
                patch.object(torch.version, "hip", install.ROCM_VERSION if device == "cuda" else None),
                patch.object(getattr(torch, device), "empty_cache"),
                # Exercise the real scoring code on CPU tensors without weights or a GPU.
                patch.object(torch.Tensor, "to", lambda tensor, target: tensor),
            ):
                bad = good.clone()
                bad[0, 0, 0] = invalid
                load = bundle.get_model.return_value.to
                load.side_effect = [Mock(return_value=(bad, None)), Mock(return_value=(good, None))]
                scores, _ = pipeline._run_stage(
                    lambda current, notify: alignment.emissions(voice, current, notify),
                    device, Mock(), 42, 55, "test",
                )
                self.assertEqual(load.call_args_list, [call(device), call("cpu")])
                self.assertTrue(torch.isfinite(scores).all())


class LinearBiasTests(unittest.TestCase):
    def test_bias_is_applied_once_even_when_the_backend_drops_it(self):
        import torch
        from karaoke import metal

        model = torch.nn.Sequential(torch.nn.Linear(3, 4), torch.nn.Linear(4, 2, bias=False))
        x = torch.ones(1, 16, 3)
        with torch.no_grad():
            model[0].bias.fill_(2)
            model[1].weight.fill_(1)
            expected = model(x)
            with patch.object(metal, "_drops_linear_bias", return_value=False):
                metal.fix_linear_bias(model)
                self.assertNotIn("forward", vars(model[0]))
            with patch.object(metal, "_drops_linear_bias", return_value=True):
                metal.fix_linear_bias(model)
                self.assertNotIn("forward", vars(model[1]))
            linear = torch.nn.functional.linear
            with patch.object(torch.nn.functional, "linear", lambda x, w, bias=None: linear(x, w)):
                torch.testing.assert_close(model(x), expected)
            torch.testing.assert_close(model(x), expected)


def _has_metal():
    if sys.platform != "darwin":
        return False
    import torch

    return torch.backends.mps.is_available()


if _has_metal():
    class MetalWhisperTests(unittest.TestCase):
        def test_five_beams_share_one_audio_input(self):
            import torch
            import whisper

            # A tiny real model exercises the sparse buffer, attention and the
            # device boundary between both networks and Whisper's beam search.
            with torch.random.fork_rng(devices=[]), torch.no_grad():
                torch.manual_seed(101)
                dims = whisper.ModelDimensions(8, 16, 64, 1, 2, 128, 12, 64, 1, 2)
                model = whisper.Whisper(dims)
                model.decoder.positional_embedding.normal_()
                mel = torch.randn(1, 8, 32)
                tokens = torch.randint(0, 128, (5, 3))
                features = model.encoder(mel)
                # Each beam must match a standalone decode of the same recording.
                expected = torch.cat([model.decoder(row, features) for row in tokens.split(1)])
                with (
                    patch.object(whisper, "load_model", return_value=model),
                    recognition._whisper_model("small", Path("test"), "mps") as gpu,
                ):
                    self.assertEqual(gpu.device.type, "mps")
                    self.assertEqual(gpu.decoder.token_embedding.weight.device.type, "mps")
                    self.assertEqual(gpu.alignment_heads.device.type, "cpu")
                    with self.subTest(stage="encoder"):
                        torch.testing.assert_close(gpu.encoder(mel.to("mps")), features, rtol=1e-4, atol=1e-4)
                    with self.subTest(stage="single beam"):
                        torch.testing.assert_close(gpu.decoder(tokens[:1], features), expected[:1],
                                                   rtol=1e-4, atol=1e-4)
                    with self.subTest(stage="five beams"):
                        torch.testing.assert_close(gpu(mel.to("mps"), tokens), expected,
                                                   rtol=1e-4, atol=1e-4)
