"""FrameBus: fan frames out to subscribers through bounded queues (P1-T4).

One producer (the capture loop) calls ``publish()``; each subscriber reads from its own
bounded queue. ``publish()`` never blocks and never waits for a consumer:

- ``latest``: queue of one; a new frame replaces an unread one (drop-oldest). For
  preview and detection, which want the newest frame.
- ``fifo``: queue of ``maxsize`` frames and at most ``max_bytes`` of pixels (1536x864
  is ~1.3 MB a frame); when it is full the *new* frame is dropped (the queue keeps an
  unbroken run of older frames). For the recorder and the PLR curve, which should not
  lose frames: every drop is counted (``stats()``) and reported through ``on_drop``.

``on_drop`` gets a small DroppedFrame record (never the pixels). The app does not use it:
the results of the recorder and of the module runners carry the counts (``recorder_drops``,
``bus_dropped``). ``latest`` drops are normal. Bus drops are separate from sensor drops,
which are found from ``sensor_ts_ns`` gaps (plan 7.2).

Frames are immutable, so every subscriber gets the same Frame object (no copy).
A queued Frame owns its pixels (Picamera2Source copies the Y plane out of the camera
buffer before it releases the request), so queues never hold camera buffers.
Counters are exact: for each subscription ``offered == enqueued + dropped_new`` and
``enqueued == delivered + dropped_old + depth``.

Frames hold biometric image data: the bus never logs them.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Literal

from iriskey.core.frame import Frame

Policy = Literal["latest", "fifo"]
DEFAULT_FIFO_BYTES = 256 * 1024 * 1024  # per fifo subscription (Pi 4: 4 GB RAM)


@dataclass(frozen=True)
class DroppedFrame:
    """What ``on_drop`` receives: no pixels, nothing biometric."""

    subscription: str
    policy: Policy
    index: int
    sensor_ts_ns: int


DropHook = Callable[[DroppedFrame], None]


class BusClosedError(Exception):
    """The bus or subscription is closed (publish() after close, or nothing left to get)."""


@dataclass(frozen=True)
class SubscriptionStats:
    """A consistent snapshot of one subscription's counters."""

    name: str
    policy: Policy
    maxsize: int
    max_bytes: int
    offered: int  # frames published while subscribed
    enqueued: int  # frames put in the queue
    delivered: int  # frames returned by get()
    dropped_old: int  # unread frames replaced by a newer one (latest)
    dropped_new: int  # new frames refused because the queue was full (fifo)
    depth: int  # frames waiting now
    max_depth: int  # highest depth seen
    queued_bytes: int  # pixel bytes waiting now

    @property
    def dropped(self) -> int:
        return self.dropped_old + self.dropped_new


class Subscription:
    """One subscriber's bounded queue. Create with ``FrameBus.subscribe()``."""

    def __init__(
        self, bus: FrameBus, name: str, policy: Policy, maxsize: int, max_bytes: int
    ) -> None:
        self._bus = bus
        self.name = name
        self.policy: Policy = policy
        self.maxsize = maxsize
        self.max_bytes = max_bytes
        self._bytes = 0
        self._cond = threading.Condition()
        self._queue: deque[Frame] = deque()
        self._closed = False
        self._offered = self._enqueued = self._delivered = 0
        self._dropped_old = self._dropped_new = self._max_depth = 0

    # --- producer side (called by FrameBus.publish) ---------------------------------

    def _offer(self, frame: Frame) -> Frame | None:
        """Queue the frame; return the frame that was dropped, if any. Never blocks."""
        with self._cond:
            if self._closed:
                return None
            self._offered += 1
            size = frame.pixels.nbytes
            dropped: Frame | None = None
            if self.policy == "latest":
                if self._queue:
                    dropped = self._queue.popleft()
                    self._bytes -= dropped.pixels.nbytes
                    self._dropped_old += 1
            elif len(self._queue) >= self.maxsize or (
                self._queue and self._bytes + size > self.max_bytes
            ):
                self._dropped_new += 1
                return frame
            self._queue.append(frame)
            self._bytes += size
            self._enqueued += 1
            self._max_depth = max(self._max_depth, len(self._queue))
            self._cond.notify()
            return dropped

    # --- consumer side --------------------------------------------------------------

    def get(self, timeout: float | None = None) -> Frame:
        """Next frame (oldest first). Raises TimeoutError, or BusClosedError when closed
        and empty (frames queued before close() are still delivered)."""
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cond:
            while not self._queue:
                if self._closed:
                    raise BusClosedError(f"subscription {self.name!r} is closed")
                remaining = None if deadline is None else deadline - time.monotonic()
                if remaining is not None and remaining <= 0:
                    raise TimeoutError(f"no frame for {self.name!r} within {timeout} s")
                self._cond.wait(remaining)
            self._delivered += 1
            frame = self._queue.popleft()
            self._bytes -= frame.pixels.nbytes
            return frame

    def __iter__(self) -> Iterator[Frame]:
        """Frames until the subscription is closed and drained."""
        while True:
            try:
                yield self.get()
            except BusClosedError:
                return

    def close(self) -> None:
        """Stop receiving frames and wake a waiting get(). Idempotent."""
        with self._cond:
            self._closed = True
            self._cond.notify_all()
        self._bus._remove(self)

    @property
    def closed(self) -> bool:
        return self._closed

    def stats(self) -> SubscriptionStats:
        with self._cond:
            return SubscriptionStats(
                name=self.name,
                policy=self.policy,
                maxsize=self.maxsize,
                max_bytes=self.max_bytes,
                offered=self._offered,
                enqueued=self._enqueued,
                delivered=self._delivered,
                dropped_old=self._dropped_old,
                dropped_new=self._dropped_new,
                depth=len(self._queue),
                max_depth=self._max_depth,
                queued_bytes=self._bytes,
            )


class FrameBus:
    """Fan-out of frames to bounded per-subscriber queues; publish() never blocks.

    ``on_drop(DroppedFrame)`` is called (outside all locks, on the producer's thread) for
    every frame a subscription drops. It must be quick; an exception from it is counted
    in ``hook_errors`` and never reaches the producer.
    """

    def __init__(self, on_drop: DropHook | None = None) -> None:
        self._lock = threading.Lock()
        self._subs: dict[str, Subscription] = {}
        self._closed = False
        self._on_drop = on_drop
        self._published = 0
        self.hook_errors = 0

    def subscribe(
        self,
        name: str,
        policy: Policy = "latest",
        maxsize: int = 1,
        max_bytes: int = DEFAULT_FIFO_BYTES,
    ) -> Subscription:
        """Add a subscriber. ``latest`` always has size 1; ``fifo`` needs ``maxsize >= 1``
        and holds at most ``max_bytes`` of pixels (at least one frame always fits)."""
        if not name:
            raise ValueError("subscription name must not be empty")
        if isinstance(maxsize, bool) or not isinstance(maxsize, int):
            raise ValueError(f"maxsize must be an int, got {maxsize!r}")
        if policy == "latest":
            if maxsize != 1:
                raise ValueError("policy 'latest' always has maxsize 1")
        elif policy == "fifo":
            if isinstance(maxsize, bool) or not isinstance(maxsize, int) or maxsize < 1:
                raise ValueError(f"policy 'fifo' needs an int maxsize >= 1, got {maxsize!r}")
        else:
            raise ValueError(f"unknown policy {policy!r} (use 'latest' or 'fifo')")
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
            raise ValueError(f"max_bytes must be an int >= 1, got {max_bytes!r}")
        with self._lock:
            if self._closed:
                raise BusClosedError("bus is closed")
            if name in self._subs:
                raise ValueError(f"subscription {name!r} already exists")
            sub = Subscription(self, name, policy, maxsize, max_bytes)
            self._subs[name] = sub
            return sub

    def publish(self, frame: Frame) -> int:
        """Offer the frame to every subscriber; return how many dropped a frame."""
        if not isinstance(frame, Frame):
            raise TypeError("publish() takes a Frame")
        with self._lock:
            if self._closed:
                raise BusClosedError("bus is closed")
            self._published += 1
            subs = list(self._subs.values())
        drops: list[DroppedFrame] = []
        for sub in subs:
            dropped = sub._offer(frame)
            if dropped is not None:
                drops.append(
                    DroppedFrame(sub.name, sub.policy, dropped.index, dropped.sensor_ts_ns)
                )
        if self._on_drop is not None:
            for drop in drops:
                try:
                    self._on_drop(drop)
                except Exception:  # noqa: BLE001 - a hook must never stop the producer
                    with self._lock:
                        self.hook_errors += 1
        return len(drops)

    @property
    def published(self) -> int:
        return self._published

    def stats(self) -> list[SubscriptionStats]:
        with self._lock:
            subs = list(self._subs.values())
        return [sub.stats() for sub in subs]

    def close(self) -> None:
        """Close the bus and every subscription (queued frames can still be read)."""
        with self._lock:
            self._closed = True
            subs = list(self._subs.values())
        for sub in subs:
            sub.close()

    def _remove(self, sub: Subscription) -> None:
        with self._lock:
            if self._subs.get(sub.name) is sub:
                del self._subs[sub.name]
