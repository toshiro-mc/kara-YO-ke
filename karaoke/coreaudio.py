"""Play interleaved stereo PCM on the default macOS Audio Queue."""

from collections import deque
import ctypes as c
from functools import cache
import time


class AudioQueueError(Exception):
    pass


def _check(status):
    if status:
        raise AudioQueueError(status)


class _Format(c.Structure):
    """AudioStreamBasicDescription."""

    _fields_ = [
        ("rate", c.c_double), ("format", c.c_uint32), ("flags", c.c_uint32),
        ("packet_bytes", c.c_uint32), ("packet_frames", c.c_uint32), ("frame_bytes", c.c_uint32),
        ("channels", c.c_uint32), ("bits", c.c_uint32), ("reserved", c.c_uint32),
    ]


class _Buffer(c.Structure):
    # Only the prefix of AudioQueueBuffer is accessed. Core Audio allocates it.
    _fields_ = [("capacity", c.c_uint32), ("data", c.c_void_p), ("size", c.c_uint32)]


class _TimeStamp(c.Structure):
    _fields_ = [
        ("sample", c.c_double), ("host", c.c_uint64), ("scalar", c.c_double),
        ("word_clock", c.c_uint64), ("smpte", c.c_uint32 * 6),
        ("flags", c.c_uint32), ("reserved", c.c_uint32),
    ]


_BufferRef = c.POINTER(_Buffer)
_Callback = c.CFUNCTYPE(None, c.c_void_p, c.c_void_p, _BufferRef)
_INVALID_RUN_STATE = -66678
_FRAME_BYTES = 4  # Two signed 16-bit samples.


@cache
def _audio_toolbox():
    api = c.CDLL("/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox")
    ptr = c.c_void_p
    api.AudioQueueNewOutput.argtypes = [c.POINTER(_Format), _Callback, ptr, ptr, ptr, c.c_uint32, c.POINTER(ptr)]
    api.AudioQueueAllocateBuffer.argtypes = [ptr, c.c_uint32, c.POINTER(_BufferRef)]
    api.AudioQueueEnqueueBuffer.argtypes = [ptr, _BufferRef, c.c_uint32, ptr]
    api.AudioQueueStart.argtypes = [ptr, c.POINTER(_TimeStamp)]
    api.AudioQueueGetCurrentTime.argtypes = [ptr, ptr, c.POINTER(_TimeStamp), ptr]
    api.AudioQueueStop.argtypes = [ptr, c.c_ubyte]
    api.AudioQueueDispose.argtypes = [ptr, c.c_ubyte]
    return api


class AudioQueue:
    """Each queue owns a fixed pool of buffers. Only the player thread writes."""

    def __init__(self, rate: int, block: int, capacity: int):
        self._api = _audio_toolbox()
        self._handle = c.c_void_p()
        self._rate = rate
        self._capacity = capacity
        self._sent = self._played = self._base = 0
        self._started = False
        # A callback only returns a buffer to the pool. Keep it alive until
        # synchronous disposal, even when playback is interrupted by seeking.
        free = self._free = deque()
        self._callback = _Callback(lambda user, queue, buf: free.append(buf))
        # kAudioFormatLinearPCM, signed integer | packed, one frame per packet.
        fmt = _Format(rate, int.from_bytes(b"lpcm", "big"), 4 | 8, _FRAME_BYTES, 1, _FRAME_BYTES, 2, 16, 0)
        _check(self._api.AudioQueueNewOutput(c.byref(fmt), self._callback, None, None, None,
                                             0, c.byref(self._handle)))
        try:
            for _ in range(capacity):
                buf = _BufferRef()
                _check(self._api.AudioQueueAllocateBuffer(self._handle, block, c.byref(buf)))
                free.append(buf)
        except BaseException:
            self.close()
            raise

    def write(self, data: bytes):
        if self._started and len(self._free) == self._capacity:
            self.elapsed_ms()
        if self._started and not self.pending():
            # The decoder stalled long enough for the queue to run dry.
            # Its clock kept running, so restart it at the next unsent frame.
            _check(self._api.AudioQueueStop(self._handle, True))
            self._started = False
            self._base = self._sent
        if not self._free or not data or len(data) > self._free[0].contents.capacity or len(data) % _FRAME_BYTES:
            raise AudioQueueError("Invalid PCM block")
        buf = self._free.popleft()
        c.memmove(buf.contents.data, data, len(data))
        buf.contents.size = len(data)
        _check(self._api.AudioQueueEnqueueBuffer(self._handle, buf, 0, None))
        self._sent += len(data) // _FRAME_BYTES
        if not self._started:
            _check(self._api.AudioQueueStart(self._handle, None))
            self._started = True
            self._last_progress = time.monotonic()

    def pending(self) -> int:
        # A buffer may be reusable before its final samples reach the speakers.
        # Let the clock reach the last sample before declaring EOF.
        if not self._handle:
            return 0
        return max(self._capacity - len(self._free), int(self._played < self._sent))

    def elapsed_ms(self) -> float:
        if self._started and self.pending():
            stamp = _TimeStamp()
            status = self._api.AudioQueueGetCurrentTime(self._handle, None, c.byref(stamp), None)
            # While starting the device, the clock may be unavailable or negative.
            if status != _INVALID_RUN_STATE:
                _check(status)
            played = min(self._sent, self._base + stamp.sample)
            if stamp.flags & 1 and played > self._played:
                self._played = played
                self._last_progress = time.monotonic()
            elif time.monotonic() - self._last_progress > 3:
                raise AudioQueueError("Audio queue clock stopped")
        return self._played * 1000 / self._rate

    def close(self):
        if self._handle:
            _check(self._api.AudioQueueDispose(self._handle, True))
            self._handle = None
            self._free.clear()
