"""Stream stereo Opus. All public positions use the padded song clock."""

from collections import deque
from contextlib import closing
import ctypes as c
import os
from pathlib import Path
import struct
import subprocess
import sys
from threading import Condition, Event, Lock, Thread
import time

from imageio_ffmpeg import get_ffmpeg_exe
import numpy as np

from . import coreaudio


RATE = 48_000
FRAME = 4  # Two signed 16-bit samples.
BLOCK = RATE * FRAME // 50
QUEUE_BLOCKS = 7  # 140 ms of output. Effect changes never flush this queue.
_FADE = np.sin(np.linspace(0, np.pi / 2, BLOCK // FRAME, dtype=np.float32))[:, None] ** 2


def _samples(ms: float, speed: float) -> int:
    return max(1, round(ms * RATE / 1000 / speed))


def _mac_time_filters(speed: float, semitones: int) -> list[str]:
    # The macOS FFmpeg wheel lacks Rubber Band. Change pitch by resampling,
    # then compensate for the actual (integer) rate to keep the song clock.
    rate = round(RATE * 2 ** (semitones / 12))
    filters = [f"asetrate={rate}", f"aresample={RATE}"] if semitones else []
    tempo = speed * RATE / rate
    # Each atempo stage should stay within 0.5–2 to avoid skipping samples.
    if tempo < .5:
        filters.append("atempo=0.5")
        tempo *= 2
    elif tempo > 2:
        filters.append("atempo=2")
        tempo /= 2
    if tempo != 1:
        filters.append(f"atempo={tempo}")
    return filters


def _command(path: Path, end: int, pad: int, start: float,
             speed: float, semitones: int, tone: int) -> list[str]:
    # Seek only in the recording. The lead-in is synthetic.
    skip = max(0, start - pad) / 1000
    mac_timing = sys.platform == "darwin" and (speed != 1 or semitones != 0)
    silence = round(max(0, pad - start) * RATE / 1000 / (speed if mac_timing else 1))
    samples = _samples(end - start, speed)
    filters = ["aformat=sample_rates=48000:channel_layouts=stereo"]
    if silence and not mac_timing:
        filters.append(f"adelay={silence}S:all=1")
    # Flush the time stretcher before trimming to the exact length.
    filters.append("apad=pad_dur=0.25")
    if mac_timing:
        filters.extend(_mac_time_filters(speed, semitones))
        # Stretching the silence with atempo can shift the first beat.
        if silence:
            filters.append(f"adelay={silence}S:all=1")
    elif speed != 1 or semitones:
        filters.append(f"rubberband=tempo={speed}:pitch={2 ** (semitones / 12)}"
                       ":channels=together:window=short:transients=mixed")
    if tone:
        filters.extend([f"bass=f=250:g={-tone}", f"treble=f=3000:g={tone}"])
    if speed != 1 or semitones or tone:
        filters.append("alimiter=limit=0.98:level=false:latency=true")
    filters.append(f"atrim=end_sample={samples}")
    return [
        get_ffmpeg_exe(), "-nostdin", "-v", "error", "-xerror", "-protocol_whitelist", "file,pipe",
        "-f", "ogg", "-ss", f"{skip:.6f}", "-i", str(path.resolve()), "-map", "0:a:0",
        "-af", ",".join(filters), "-ar", str(RATE), "-ac", "2", "-f", "s16le", "pipe:1",
    ]


class _Header(c.Structure):
    """WAVEHDR. Retain the Python bytes and header until WinMM releases both."""

    _fields_ = [
        ("data", c.c_char_p), ("length", c.c_uint32), ("recorded", c.c_uint32),
        ("user", c.c_size_t), ("flags", c.c_uint32), ("loops", c.c_uint32),
        ("next", c.c_void_p), ("reserved", c.c_size_t),
    ]


class _DeviceError(Exception):
    pass


def _check(result):
    if result:
        raise _DeviceError(result)


class _WinMM:
    """Non-blocking, bounded queue on the default Windows playback device."""

    def __init__(self):
        if os.name != "nt":
            raise _DeviceError()
        self.api = c.WinDLL("winmm")
        self.handle = c.c_void_p()
        self.headers = deque()
        # WAVEFORMATEX, WAVE_FORMAT_PCM, WAVE_MAPPER, CALLBACK_NULL.
        fmt = struct.pack("<HHIIHHH", 1, 2, RATE, RATE * FRAME, FRAME, 16, 0)
        _check(self.api.waveOutOpen(c.byref(self.handle), -1, fmt, 0, 0, 0))

    def write(self, data: bytes):
        header = _Header(data, len(data))
        _check(self.api.waveOutPrepareHeader(self.handle, c.byref(header), c.sizeof(header)))
        self.headers.append(header)
        _check(self.api.waveOutWrite(self.handle, c.byref(header), c.sizeof(header)))

    def pending(self) -> int:
        while self.headers and self.headers[0].flags & 1:  # WHDR_DONE
            header = self.headers[0]
            _check(self.api.waveOutUnprepareHeader(self.handle, c.byref(header), c.sizeof(header)))
            self.headers.popleft()
        return len(self.headers)

    def elapsed_ms(self) -> float:
        # MMTIME. Some drivers substitute TIME_MS or TIME_BYTES for TIME_SAMPLES.
        position = (c.c_uint32 * 3)(2, 0, 0)
        _check(self.api.waveOutGetPosition(self.handle, c.byref(position), c.sizeof(position)))
        unit, value, _ = position
        if unit == 1:
            return value
        if unit in (2, 4):
            return value * 1000 / RATE / (FRAME if unit == 4 else 1)
        raise _DeviceError()

    def close(self):
        self.api.waveOutReset(self.handle)
        for header in self.headers:
            self.api.waveOutUnprepareHeader(self.handle, c.byref(header), c.sizeof(header))
        self.api.waveOutClose(self.handle)


def _WaveOut():
    if sys.platform == "darwin":
        return coreaudio.AudioQueue(RATE, BLOCK, QUEUE_BLOCKS)
    return _WinMM()


def _crossfade(old: bytes, new: bytes) -> bytes:
    """Blend one 20 ms block, with the same smooth gain ramp on both channels."""
    a = np.frombuffer(old, dtype="<i2").reshape(-1, 2)
    b = np.frombuffer(new, dtype="<i2").reshape(-1, 2)
    return np.rint(a * (1 - _FADE) + b * _FADE).astype("<i2").tobytes()


class _Decoder:
    """Decode ahead on a separate thread. A cold pipe must never block the device."""

    def __init__(self, path, end, pad, start, settings):
        self.settings = settings
        self.start = start
        self.size = _samples(end - start, settings[0]) * FRAME
        self.offset = 0
        self._data = bytearray()
        self._changed = Condition()
        self._stopping = self._done = self._failed = False
        self._process = None
        cmd = _command(path, end, pad, start, *settings[:3])
        self.thread = Thread(target=self._decode, args=(cmd,), name="Karaoke decoder", daemon=True)
        self.thread.start()

    def _decode(self, command):
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  creationflags=flags) as process:
                with self._changed:
                    if self._stopping:
                        process.kill()
                        return
                    self._process = process
                while True:
                    with self._changed:
                        self._changed.wait_for(lambda: self._stopping or len(self._data) < 16 * BLOCK)
                        if self._stopping:
                            return
                    data = process.stdout.read(BLOCK)
                    if not data:
                        self._failed = process.wait() != 0
                        break
                    with self._changed:
                        self._data.extend(data)
        except (OSError, subprocess.SubprocessError):
            self._failed = True
        finally:
            with self._changed:
                self._process = None
                self._done = True

    @property
    def position_ms(self):
        return self.start + self.offset / FRAME * 1000 / RATE * self.settings[0]

    def take(self, at_ms=None):
        """None while warming up, empty bytes at EOF, otherwise interleaved stereo."""
        with self._changed:
            if self._done and (self._failed or self.offset + len(self._data) != self.size):
                raise RuntimeError("Audio decode failed")
            if at_ms is not None:
                # The outgoing decoder kept playing during startup. Discard preroll
                # and catch up to its next unsent sample, even after a slow launch.
                frame = round((at_ms - self.start) * RATE / 1000 / self.settings[0])
                skip = min(len(self._data), max(0, frame * FRAME - self.offset))
                del self._data[:skip]
                self.offset += skip
                self._changed.notify()
            reserve = 4 * BLOCK if at_ms is not None or not self.offset else BLOCK
            if not self._done and len(self._data) < reserve:
                return None
            block = bytes(self._data[:BLOCK])
            del self._data[:len(block)]
            self.offset += len(block)
            self._changed.notify()
            return block

    def stop(self):
        with self._changed:
            self._stopping = True
            self._changed.notify()
            if self._process and self._process.poll() is None:
                self._process.kill()


class AudioPlayer:
    """Pause and seek reset the stream. Effects only change future audio blocks."""

    def __init__(self, path: Path, duration_ms: int, pad_ms: int, *, original: Path | None = None):
        self._path = path
        self._original = original
        self._end = duration_ms + pad_ms
        self._pad = pad_ms
        self._settings = (1.0, 0, 0, False)
        self._lock = Lock()
        self._thread = self._cancel = None
        self._closed = False
        self._position = 0.0
        self._clock = None
        self.error: str | None = None

    @property
    def paused(self) -> bool:
        return self._cancel is None

    @property
    def finished(self) -> bool:
        return self.paused and self._position >= self._end

    @property
    def position_ms(self) -> float:
        with self._lock:
            return self._now()

    def _now(self):
        # Interpolate for at most one frame between hardware position readings.
        # Never advance on decoder startup, or indefinitely during a stall.
        if self._clock:
            at, stamp, speed = self._clock
            elapsed = min(1 / 60, time.perf_counter() - stamp)
            predicted = at + elapsed * 1000 * speed
            self._position = max(self._position, min(self._end, predicted))
        return self._position

    def _move(self, ms: float, resume: bool):
        if self._closed:
            return
        if self._cancel:
            self._cancel.set()
        self._position = min(self._end, max(0, ms))
        self._clock = None
        if resume:
            self.error = None
        self._cancel = Event() if resume and self._position < self._end else None
        if self._cancel and self._thread is None:
            self._thread = Thread(target=self._worker, name="Karaoke audio", daemon=True)
            self._thread.start()

    def play(self):
        with self._lock:
            if self.paused:
                self._move(0 if self.finished else self._position, True)

    def pause(self):
        with self._lock:
            if not self.paused:
                self._move(self._now(), False)

    def seek(self, ms: float):
        with self._lock:
            self._move(ms, not self.paused)

    def configure(self, speed: float, semitones: int, tone: int):
        if not (0.5 <= speed <= 1.5 and -6 <= semitones <= 6 and -5 <= tone <= 5):
            raise ValueError("Invalid playback settings")
        with self._lock:
            self._settings = (float(speed), int(semitones), int(tone), self.vocals)

    @property
    def has_vocals(self):
        return self._original is not None

    @property
    def vocals(self):
        return self._settings[3]

    def set_vocals(self, enabled: bool):
        with self._lock:
            self._settings = (*self._settings[:3], self.has_vocals and bool(enabled))

    def close(self):
        with self._lock:
            self._move(self._now(), False)
            self._closed = True
            thread = self._thread
        if thread:
            thread.join(timeout=1)

    def _worker(self):
        while True:
            with self._lock:
                cancel = self._cancel
                if not cancel:
                    self._thread = None
                    return
                start, settings = self._position, self._settings
            error = None
            try:
                self._stream(cancel, start, settings)
            except coreaudio.AudioQueueError:
                error = "Проверьте устройство вывода звука в macOS."
            except _DeviceError:
                error = "Проверьте устройство вывода звука в Windows."
            except (OSError, RuntimeError, subprocess.SubprocessError):
                error = "Не удалось воспроизвести аудиодорожку."
            with self._lock:
                if not cancel.is_set():
                    self._position = self._now() if error else self._end
                    self.error = error
                    self._clock = self._cancel = None

    def _stream(self, cancel, start, settings):
        def decode(at, options):
            source = self._original if options[3] else self._path
            return _Decoder(source, self._end, self._pad, at, options)

        active = decode(start, settings)
        incoming = None
        retired = []

        def retire(decoder):
            decoder.stop()
            retired[:] = [thread for thread in retired if thread.is_alive()]
            retired.append(decoder.thread)

        # Each entry maps an output-device time to the corresponding song
        # position and speed. Several transitions can be queued but not yet heard.
        timeline = deque([(0.0, start, settings[0])])
        sent = last = 0
        eof = False
        try:
            with closing(_WaveOut()) as device:
                while not cancel.is_set():
                    with self._lock:
                        requested = self._settings
                    if incoming and incoming.settings != requested:
                        retire(incoming)
                        incoming = None
                    at = active.position_ms
                    if not incoming and requested != active.settings and self._end - at > 100:
                        # Give the pitch shifter and equalizer a little signal history.
                        incoming = decode(max(0, at - 100), requested)

                    queued = device.pending()
                    if eof and not queued:
                        return
                    block = None
                    if not eof and queued < QUEUE_BLOCKS:
                        block = active.take()
                        if block == b"":
                            eof = True
                        elif block and incoming and self._end - at > 40:
                            fresh = incoming.take(at)
                            if fresh:
                                block = _crossfade(block, fresh)
                                retire(active)
                                active, incoming = incoming, None
                                timeline.append((sent * 1000 / RATE, at, active.settings[0]))
                    if block:
                        if cancel.is_set():
                            return
                        device.write(block)
                        sent += len(block) // FRAME
                    else:
                        cancel.wait(.004)

                    elapsed = device.elapsed_ms()
                    if elapsed > last:
                        last = elapsed
                        while len(timeline) > 1 and elapsed >= timeline[1][0]:
                            timeline.popleft()
                        origin, position, speed = timeline[0]
                        position += (elapsed - origin) * speed
                        with self._lock:
                            if not cancel.is_set():
                                self._clock = position, time.perf_counter(), speed
        finally:
            retire(active)
            if incoming:
                retire(incoming)
            for thread in retired:
                thread.join()
