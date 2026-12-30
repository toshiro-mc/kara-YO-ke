"""Measure the app's Whisper stage with local models on Apple Silicon.

Run .venv/bin/python -m tools.benchmark_whisper from the repository root.
"""
import gc
from pathlib import Path
import re
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter

import torch
import whisper

from karaoke import audio, models, pipeline, recognition


SAMPLES = (
    (
        "ru-short.wav", "ru", "Milena", 145,
        "Аня, ты уже в Казани? Встретимся у старых часов на площади. "
        "Если пойдёт дождь, я буду ждать тебя в книжном магазине за углом. "
        "Позвони мне, когда выйдешь из метро.",
    ),
    (
        "en-short.wav", "en", "Samantha", 140,
        "Hi, this is Robin. I left my blue jacket on the train from Portland. "
        "Could you check the last carriage before it leaves the station? "
        "There's a pair of silver keys in the front pocket.",
    ),
    (
        "ru-long.wav", "ru", "Milena", 175,
        "Вчера мы с Мишей вернулись из Петрозаводска. "
        "Я обещала рассказать, как мы нашли дом у озера, и вот наконец появилось время. "
        "Наш водитель свернул к реке, высадил нас возле моста и показал на тропинку между соснами. "
        "Держитесь левее, повторил он. У большой берёзы держитесь левее. "
        "Только через полчаса мы поняли, что в этом лесу едва ли найдутся две одинаковые сосны, "
        "зато все берёзы похожи друг на друга. Мы уже собирались идти обратно, "
        "когда за поворотом послышался лай. К нам бежала рыжая собака, а следом за ней шёл хозяин дома. "
        "Оказалось, что мы всё это время ходили кругами возле его забора.",
    ),
    (
        "en-long.wav", "en", "Daniel", 170,
        "On Friday morning, my neighbour Claire asked if I could help her move a piano across Bristol. "
        "I thought she had booked a van, and she thought I still had the keys to my brother's garage. "
        "We stood outside in the rain for a minute, wondering what to do. "
        "Then a man in a yellow coat leaned out of the window and called down to us. "
        "Try the theatre, he said. Try the theatre across the road. "
        "It turned out that the stage crew had just finished a rehearsal, "
        "and they were heading in exactly the right direction. "
        "By the time the rain stopped, the piano was sitting in its new home, "
        "and Claire was making tea for everyone in the kitchen.",
    ),
)


def samples(directory):
    for filename, language, speaker, rate, text in SAMPLES:
        path = Path(directory) / filename
        subprocess.run([
            "/usr/bin/say", "-v", speaker, "-r", str(rate), "-o", str(path),
            "--file-format=WAVE", "--data-format=LEI16@16000", text,
        ], check=True)
        yield filename, language, words(text), audio.mono16(audio.decode(path))


def words(text):
    return re.findall(r"[^\W_]+", text.casefold().replace("ё", "е").replace("’", "").replace("'", ""))


def edits(reference, hypothesis):
    """Levenshtein distance for word or character sequences."""
    previous = list(range(len(hypothesis) + 1))
    for i, left in enumerate(reference, 1):
        row = [i]
        for j, right in enumerate(hypothesis, 1):
            row.append(min(row[-1] + 1, previous[j] + 1, previous[j - 1] + (left != right)))
        previous = row
    return previous[-1]


def timestamp(device):
    if device == "mps":
        torch.mps.synchronize()
    return perf_counter()


def measure(voice, name, device):
    # Load once per file as in convert(). Bypass the stage's CPU fallback
    # and inspect both network outputs before the beam search hooks.
    gc.collect()
    if device == "mps":
        torch.mps.empty_cache()
    devices = set()

    def verify(module, inputs, output):
        devices.add((type(module).__name__, output.device.type))

    start = timestamp(device)
    windows = recognition.vocal_sections(voice)
    with recognition._whisper_model(name, models.ROOT, device) as model:
        for network in (model.encoder, model.decoder):
            network.register_forward_hook(verify, prepend=True)
        ready = timestamp(device)
        sections, lang = recognition._transcribe(voice, windows, model, "auto", device, lambda _: None)
        done = timestamp(device)
    if devices != {("AudioEncoder", device), ("TextDecoder", device)}:
        raise RuntimeError(f"Unexpected network devices {devices}")
    text = " ".join(word.text for _, _, lyrics in sections for word in lyrics)
    return done - start, done - ready, lang, text


def benchmark(data, name):
    times = {"cpu": [], "mps": []}
    word_count = sum(len(ref) for _, _, ref, _ in data)
    char_count = sum(len("".join(ref)) for _, _, ref, _ in data)
    for iteration in range(3):
        errors = {"cpu": [0, 0], "mps": [0, 0]}
        for device in times:
            times[device].append([0.0, 0.0])
        for index, (filename, language, reference, voice) in enumerate(data):
            order = ("cpu", "mps") if (iteration + index) % 2 == 0 else ("mps", "cpu")
            transcripts = {}
            for device in order:
                total, inference, detected, text = measure(voice, name, device)
                transcripts[device] = (detected, text)
                times[device][-1][0] += total
                times[device][-1][1] += inference
                result = words(text)
                errors[device][0] += edits(reference, result)
                errors[device][1] += edits("".join(reference), "".join(result))
                print(f"{name} {iteration + 1} {device} {filename} {total:.2f}s "
                      f"language {detected}/{language}  {text}", flush=True)
            if transcripts["cpu"] != transcripts["mps"]:
                print(f"CPU and MPS differ on {filename}")
        for device, (word_errors, char_errors) in errors.items():
            print(f"{name} {iteration + 1} {device} WER {word_errors}/{word_count} "
                  f"CER {char_errors}/{char_count}")
    for device, runs in times.items():
        total, inference = map(median, zip(*runs))
        print(f"{name} {device} median per set {total:.2f}s including load, {inference:.2f}s inference")


if __name__ == "__main__":
    if pipeline._device() != "mps":
        raise SystemExit("Run on Apple Silicon with MPS enabled.")
    print(f"PyTorch {torch.__version__}, {torch.get_num_threads()} threads, Whisper {whisper.__version__}")
    with TemporaryDirectory() as folder:
        data = list(samples(folder))
    print(f"{sum(len(voice) for *_, voice in data) / 16000:.2f}s of synthetic speech")
    for model_name in ("turbo", "small"):
        benchmark(data, model_name)
