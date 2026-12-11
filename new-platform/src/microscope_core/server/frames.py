"""Live frames on shared memory.

The server writes frames into a ring of fixed slots; clients on the same PC map the
same memory and read the newest slot. Only a small "frame" event goes over the
socket. Each slot has a sequence counter written before and after the pixels
(a seqlock), so a reader never returns a half-written frame.

Slot header (5 x int64): seq, frame_number, timestamp_ns, height, width. Pixels uint16.
Global header (1 x int64): total frames written.
"""
from __future__ import annotations

import threading
import time
from multiprocessing import shared_memory

import numpy as np

_HDR = 5
_GLOBAL = 1


class FrameRing:
    def __init__(self, name: str, slots: int = 8, max_pixels: int = 2048 * 2048, create: bool = True) -> None:
        self.slots = slots
        self.max_pixels = max_pixels
        self.slot_bytes = _HDR * 8 + max_pixels * 2
        size = _GLOBAL * 8 + slots * self.slot_bytes
        if create:
            try:  # a crashed server may have left it behind
                old = shared_memory.SharedMemory(name=name)
                old.close()
                old.unlink()
            except FileNotFoundError:
                pass
            self.shm = shared_memory.SharedMemory(name=name, create=True, size=size)
            self._count()[0] = 0
        else:
            self.shm = shared_memory.SharedMemory(name=name)
        self.name = name
        self._lock = threading.Lock()

    def _count(self) -> np.ndarray:
        return np.ndarray((1,), np.int64, self.shm.buf, 0)

    def _slot(self, i: int) -> tuple[np.ndarray, np.ndarray]:
        off = _GLOBAL * 8 + i * self.slot_bytes
        hdr = np.ndarray((_HDR,), np.int64, self.shm.buf, off)
        pix = np.ndarray((self.max_pixels,), np.uint16, self.shm.buf, off + _HDR * 8)
        return hdr, pix

    def write(self, frame_number: int, img: np.ndarray) -> int:
        """Store a frame; returns its slot index."""
        h, w = img.shape
        if h * w > self.max_pixels:
            raise ValueError(f"frame {w}x{h} larger than ring slots")
        with self._lock:
            count = int(self._count()[0])
            i = count % self.slots
            hdr, pix = self._slot(i)
            hdr[0] += 1                        # odd = being written
            pix[: h * w] = img.astype(np.uint16, copy=False).ravel()
            hdr[1:5] = (frame_number, time.time_ns(), h, w)
            hdr[0] += 1                        # even = consistent
            self._count()[0] = count + 1
        return i

    def latest(self) -> tuple[int, float, np.ndarray] | None:
        """(frame_number, timestamp_s, image copy) of the newest frame, or None."""
        for _ in range(10):
            count = int(self._count()[0])
            if count == 0:
                return None
            hdr, pix = self._slot((count - 1) % self.slots)
            seq = int(hdr[0])
            if seq % 2:
                continue
            number, ts, h, w = (int(x) for x in hdr[1:5])
            img = pix[: h * w].reshape(h, w).copy()
            if int(hdr[0]) == seq:
                return number, ts / 1e9, img
        return None

    def close(self, unlink: bool = False) -> None:
        self.shm.close()
        if unlink:
            try:
                self.shm.unlink()
            except FileNotFoundError:
                pass
