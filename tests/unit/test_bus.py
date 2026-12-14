"""FrameBus: bounded latest/fifo queues, exact counters, producer never blocks (P1-T4).

Evidence: synthetic.
"""

from __future__ import annotations

import threading
import time

import numpy as np
import pytest

from iriskey.core.bus import BusClosedError, DroppedFrame, FrameBus, SubscriptionStats
from iriskey.core.frame import Frame


def _frame(i: int) -> Frame:
    return Frame(index=i, sensor_ts_ns=1_000 + i * 8_333_333, pixels=np.zeros((4, 4), np.uint8))


def _check_invariants(s: SubscriptionStats) -> None:
    assert s.offered == s.enqueued + s.dropped_new
    assert s.enqueued == s.delivered + s.dropped_old + s.depth
    assert 0 <= s.depth <= s.max_depth <= s.maxsize
    assert s.queued_bytes == s.depth * 16  # 4x4 test frames


# --- policies -------------------------------------------------------------------------


def test_latest_keeps_only_the_newest_frame() -> None:
    bus = FrameBus()
    sub = bus.subscribe("preview", "latest")
    for i in range(5):
        bus.publish(_frame(i))
    assert sub.get(timeout=0).index == 4
    s = sub.stats()
    assert (s.offered, s.enqueued, s.delivered, s.dropped_old, s.dropped_new) == (5, 5, 1, 4, 0)
    assert s.depth == 0 and s.max_depth == 1
    _check_invariants(s)


def test_fifo_keeps_order_and_drops_new_frames_when_full() -> None:
    bus = FrameBus()
    sub = bus.subscribe("recorder", "fifo", maxsize=3)
    for i in range(5):
        bus.publish(_frame(i))
    assert [sub.get(timeout=0).index for _ in range(3)] == [0, 1, 2]
    s = sub.stats()
    assert (s.offered, s.enqueued, s.delivered, s.dropped_old, s.dropped_new) == (5, 3, 3, 0, 2)
    assert s.dropped == 2 and s.max_depth == 3
    _check_invariants(s)


def test_fifo_that_keeps_up_loses_nothing() -> None:
    bus = FrameBus()
    sub = bus.subscribe("plr", "fifo", maxsize=2)
    got = []
    for i in range(100):
        bus.publish(_frame(i))
        got.append(sub.get(timeout=0).index)
    assert got == list(range(100))
    assert sub.stats().dropped == 0


def test_every_subscriber_gets_the_same_frame_object() -> None:
    bus = FrameBus()
    a = bus.subscribe("a")
    b = bus.subscribe("b", "fifo", maxsize=4)
    frame = _frame(0)
    bus.publish(frame)
    assert a.get(timeout=0) is frame
    assert b.get(timeout=0) is frame
    assert bus.published == 1


def test_subscriber_added_later_sees_only_later_frames() -> None:
    bus = FrameBus()
    bus.publish(_frame(0))
    sub = bus.subscribe("late", "fifo", maxsize=4)
    bus.publish(_frame(1))
    assert sub.get(timeout=0).index == 1
    assert sub.stats().offered == 1


# --- the acceptance check: a slow consumer never blocks the producer -----------------


@pytest.mark.parametrize(("policy", "maxsize"), [("latest", 1), ("fifo", 8)])
def test_slow_consumer_never_blocks_the_producer(policy: str, maxsize: int) -> None:
    bus = FrameBus()
    sub = bus.subscribe("slow", policy, maxsize=maxsize)  # type: ignore[arg-type]
    stop = threading.Event()
    seen: list[int] = []

    def consumer() -> None:
        while not stop.is_set():
            try:
                seen.append(sub.get(timeout=0.05).index)
            except TimeoutError:
                continue
            except Exception:  # noqa: BLE001 - BusClosedError ends the loop
                return
            time.sleep(0.01)  # 100x slower than the producer

    thread = threading.Thread(target=consumer)
    thread.start()
    frames = [_frame(i) for i in range(5_000)]
    worst = 0.0
    t_all = time.perf_counter()
    for frame in frames:
        t0 = time.perf_counter()
        bus.publish(frame)
        worst = max(worst, time.perf_counter() - t0)
    total = time.perf_counter() - t_all
    stop.set()
    thread.join(5)
    s = sub.stats()
    print(
        f"\n[synthetic] {policy}: 5000 publishes in {total * 1000:.1f} ms, "
        f"worst {worst * 1e6:.0f} us, delivered {s.delivered}, dropped {s.dropped}"
    )
    assert total < 2.0  # 5000 frames would take 50 s if the producer waited
    assert worst < 0.1
    assert s.offered == 5_000 and s.dropped > 0
    _check_invariants(s)
    assert seen == sorted(seen)  # delivery order is never reversed


def test_counters_stay_exact_with_concurrent_consumers() -> None:
    bus = FrameBus()
    subs = [bus.subscribe(f"s{i}", "fifo", maxsize=16) for i in range(3)]
    subs.append(bus.subscribe("latest"))
    stop = threading.Event()

    def drain(sub) -> None:  # type: ignore[no-untyped-def]
        while not stop.is_set():
            try:
                sub.get(timeout=0.01)
            except TimeoutError:
                continue

    threads = [threading.Thread(target=drain, args=(s,)) for s in subs]
    for t in threads:
        t.start()
    for i in range(20_000):
        bus.publish(_frame(i))
    stop.set()
    for t in threads:
        t.join(5)
    for s in bus.stats():
        assert s.offered == 20_000
        _check_invariants(s)


# --- drop hook (later the frames_dropped event) --------------------------------------


def test_on_drop_reports_each_dropped_frame() -> None:
    drops: list[tuple[str, int]] = []
    seen: list[DroppedFrame] = []

    def hook(drop: DroppedFrame) -> None:
        seen.append(drop)
        drops.append((drop.subscription, drop.index))

    bus = FrameBus(on_drop=hook)
    bus.subscribe("rec", "fifo", maxsize=1)
    bus.subscribe("view", "latest")
    for i in range(3):
        assert bus.publish(_frame(i)) == (0 if i == 0 else 2)
    # fifo drops the new frame (1, 2); latest drops the old one (0, 1)
    assert drops == [("rec", 1), ("view", 0), ("rec", 2), ("view", 1)]
    assert seen[0] == DroppedFrame("rec", "fifo", 1, _frame(1).sensor_ts_ns)
    assert not hasattr(seen[0], "pixels")  # the hook never gets image data


def test_a_failing_drop_hook_never_reaches_the_producer() -> None:
    def broken(drop: DroppedFrame) -> None:
        raise RuntimeError("hook failed")

    bus = FrameBus(on_drop=broken)
    bus.subscribe("view")
    for i in range(3):
        bus.publish(_frame(i))
    assert bus.hook_errors == 2


# --- get / close ----------------------------------------------------------------------


def test_get_times_out_when_empty() -> None:
    sub = FrameBus().subscribe("x")
    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        sub.get(timeout=0.05)
    assert time.monotonic() - t0 < 1.0


def test_close_wakes_a_waiting_consumer_after_queued_frames() -> None:
    bus = FrameBus()
    sub = bus.subscribe("rec", "fifo", maxsize=4)
    bus.publish(_frame(0))
    bus.publish(_frame(1))
    bus.close()
    assert [f.index for f in sub] == [0, 1]  # queued frames survive close
    with pytest.raises(BusClosedError):
        sub.get(timeout=1)
    with pytest.raises(BusClosedError):
        bus.publish(_frame(2))
    with pytest.raises(BusClosedError):
        bus.subscribe("new")


def test_close_from_another_thread_ends_a_blocked_get() -> None:
    bus = FrameBus()
    sub = bus.subscribe("x")
    errors: list[BaseException] = []

    def waiter() -> None:
        try:
            sub.get()
        except BaseException as exc:  # noqa: BLE001 - collected for the assert
            errors.append(exc)

    thread = threading.Thread(target=waiter)
    thread.start()
    time.sleep(0.05)
    bus.close()
    thread.join(5)
    assert not thread.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], BusClosedError)


def test_closed_subscription_gets_no_more_frames_and_frees_its_name() -> None:
    bus = FrameBus()
    sub = bus.subscribe("x", "fifo", maxsize=2)
    sub.close()
    sub.close()  # idempotent
    bus.publish(_frame(0))
    assert sub.closed and sub.stats().offered == 0
    assert bus.stats() == []
    again = bus.subscribe("x")
    bus.publish(_frame(1))
    assert again.get(timeout=0).index == 1


# --- validation -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("policy", "maxsize"),
    [
        ("latest", 2),
        ("latest", True),
        ("fifo", 0),
        ("fifo", -1),
        ("fifo", True),
        ("fifo", 1.5),
        ("lifo", 1),
    ],
)
def test_bad_policy_or_size_is_rejected(policy: str, maxsize: object) -> None:
    with pytest.raises(ValueError):
        FrameBus().subscribe("x", policy, maxsize)  # type: ignore[arg-type]


def test_names_must_be_unique_and_not_empty() -> None:
    bus = FrameBus()
    bus.subscribe("x")
    with pytest.raises(ValueError):
        bus.subscribe("x")
    with pytest.raises(ValueError):
        bus.subscribe("")


def test_publish_takes_only_frames() -> None:
    with pytest.raises(TypeError):
        FrameBus().publish(np.zeros((4, 4), np.uint8))  # type: ignore[arg-type]


def test_fifo_byte_limit_drops_new_frames_but_always_fits_one() -> None:
    bus = FrameBus()
    sub = bus.subscribe("rec", "fifo", maxsize=100, max_bytes=40)  # 4x4 frames: 16 bytes
    for i in range(5):
        bus.publish(_frame(i))
    s = sub.stats()
    assert (s.depth, s.dropped_new, s.queued_bytes) == (2, 3, 32)
    _check_invariants(s)
    tiny = bus.subscribe("tiny", "fifo", maxsize=4, max_bytes=1)
    bus.publish(_frame(5))
    assert tiny.stats().depth == 1  # one frame always fits


@pytest.mark.parametrize("max_bytes", [0, -1, True, 1.5])
def test_max_bytes_is_validated(max_bytes: object) -> None:
    with pytest.raises(ValueError):
        FrameBus().subscribe("x", "fifo", maxsize=2, max_bytes=max_bytes)  # type: ignore[arg-type]
