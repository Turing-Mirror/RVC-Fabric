"""Bounded float32 microphone producer for the native voice-output mixer.

The mapping is created by the shell. This process only attaches and publishes
complete frames; it never opens an output audio device.
"""

import math
import struct
import threading
from multiprocessing.shared_memory import SharedMemory

import numpy as np


MAGIC = b"FABPCM01"
VERSION = 1
HEADER_BYTES = 64
# The epoch, write cursor and read cursor follow each other from here, 8 bytes each.
EPOCH_OFFSET = 24


def _counters(buffer):
    """The epoch, write and read counters as one aligned uint64 view.

    The shell reads and writes these counters while this process runs, so each
    access must be a single 8-byte load or store. struct "<Q" moves one byte at a
    time, and the shell could see a half-written cursor. A NumPy element access on
    an aligned native uint64 is one machine load or store, which x64 keeps atomic.
    """
    return np.ndarray((3,), dtype=np.uint64, buffer=buffer, offset=EPOCH_OFFSET)


class PcmBridgeWriter:
    def __init__(self, name, epoch):
        self.shm = SharedMemory(name=name, create=False)
        try:
            buffer = self.shm.buf
            if len(buffer) < HEADER_BYTES or bytes(buffer[:8]) != MAGIC:
                raise ValueError("invalid_pcm_bridge_magic")
            version, capacity, sample_rate = struct.unpack_from("<III", buffer, 8)
            channels = struct.unpack_from("<H", buffer, 20)[0]
            actual_epoch = struct.unpack_from("<Q", buffer, EPOCH_OFFSET)[0]
            if version != VERSION or not capacity or not sample_rate or not channels:
                raise ValueError("invalid_pcm_bridge_header")
            if actual_epoch != epoch:
                raise ValueError("invalid_pcm_bridge_epoch")
            required = HEADER_BYTES + capacity * channels * 4
            if required > len(buffer):
                raise ValueError("pcm_bridge_buffer_too_small")
            self.capacity = capacity
            self.sample_rate = sample_rate
            self.channels = channels
            self.epoch = epoch
            # close() runs on the stream thread while publish() may still run on the output thread.
            # The view points straight into the mapping, so it is only used under this lock,
            # and never kept in a local that could outlive it.
            self._lock = threading.Lock()
            self._cursors = _counters(buffer)
        except Exception:
            self._cursors = None
            self.shm.close()
            raise

    def close(self):
        with self._lock:
            self._cursors = None
            self.shm.close()

    def publish(self, samples, source_rate):
        """Return False on a full ring, stale epoch or closed bridge; never block inference."""
        if source_rate <= 0:
            raise ValueError("invalid_pcm_source_rate")
        pcm = np.asarray(samples, dtype=np.float32)
        if pcm.ndim == 1:
            pcm = pcm.reshape(-1, 1)
        if pcm.ndim != 2 or pcm.shape[1] == 0:
            raise ValueError("invalid_pcm_source_channels")
        if pcm.shape[1] != self.channels:
            if self.channels == 1:
                pcm = pcm.mean(axis=1, keepdims=True)
            elif pcm.shape[1] == 1:
                pcm = np.repeat(pcm, self.channels, axis=1)
            else:
                raise ValueError("unsupported_pcm_channel_conversion")
        if source_rate != self.sample_rate:
            from scipy.signal import resample_poly

            divisor = math.gcd(source_rate, self.sample_rate)
            pcm = resample_poly(
                pcm, self.sample_rate // divisor, source_rate // divisor, axis=0
            )
        pcm = np.ascontiguousarray(pcm, dtype="<f4")
        frames = int(pcm.shape[0])
        if frames == 0:
            return True
        if frames > self.capacity:
            raise ValueError("pcm_bridge_block_too_large")
        raw = memoryview(pcm).cast("B")
        frame_bytes = self.channels * 4
        with self._lock:
            if self._cursors is None or int(self._cursors[0]) != self.epoch:
                return False
            read = int(self._cursors[2])
            write = int(self._cursors[1])
            if write < read or write - read > self.capacity:
                raise ValueError("invalid_pcm_bridge_cursor")
            if frames > self.capacity - (write - read):
                return False
            start = write % self.capacity
            first = min(frames, self.capacity - start)
            data = self.shm.buf
            first_offset = HEADER_BYTES + start * frame_bytes
            first_bytes = first * frame_bytes
            data[first_offset:first_offset + first_bytes] = raw[:first_bytes]
            if first < frames:
                tail = (frames - first) * frame_bytes
                data[HEADER_BYTES:HEADER_BYTES + tail] = raw[first_bytes:]
            self._cursors[1] = write + frames
        return True
