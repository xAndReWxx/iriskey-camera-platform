"""Picamera2Source against a fake Picamera2 (P1-T2). Evidence type: synthetic.

The fake follows the Picamera2 0.3.39 API used by the adapter and is stateful
(ISSUE-016): a closed camera refuses further calls, jobs can complete late from
another thread, stop() can cancel pending jobs, make_array() returns a copy.
"""

from __future__ import annotations

import gc
import io
import os
import sys
import threading
import time
import weakref
from concurrent.futures import CancelledError
from dataclasses import replace
from typing import Any

import numpy as np
import pytest

from iriskey.camera.capabilities import (
    CapabilityError,
    EncoderCapable,
    EncoderSettings,
    StillCapable,
)
from iriskey.camera.picamera2_source import Picamera2Source
from iriskey.camera.profiles import load_profile
from iriskey.camera.source import (
    CameraBusyError,
    CameraCloseError,
    CameraSource,
    SourceFailedError,
    SourceNotStartedError,
    SourceStoppedError,
)

PROFILE = load_profile("eye-120")
POSIX = os.name == "posix"


class FakeRequest:
    def __init__(self, camera: FakePicamera2, w: int, h: int, seq: int, meta: dict) -> None:
        # YUV420 planar: Y (h rows) then U and V (h/2 rows in total), stride = width.
        self.camera = camera
        self.array = np.full((h * 3 // 2, w), 7, dtype=np.uint8)
        self.array[:h, :w] = seq % 200
        self.metadata = meta
        self.released = False

    def make_array(self, name: str) -> np.ndarray:
        assert name == "main"
        self.camera.check_open()
        return self.array.copy()  # the real make_array copies the buffer too

    def get_metadata(self) -> dict[str, Any]:
        return dict(self.metadata)

    def release(self) -> None:
        self.camera.check_open()
        self.released = True


class FakeJob:
    def __init__(self) -> None:
        self.done = threading.Event()
        self.request: FakeRequest | None = None
        self.cancelled = False


class FakePicamera2:
    def __init__(
        self,
        *,
        fail_on: str | None = None,
        stall: bool = False,
        delay: float = 0.0,
        cancel_on_stop: bool = False,
        stop_waits_for_jobs: bool = False,
        timestamps: list[int] | None = None,
    ) -> None:
        self.fail_on = fail_on
        self.stall = stall
        self.delay = delay
        self.cancel_on_stop = cancel_on_stop
        # Real Picamera2 0.3.39: stop() waits (no limit) while another job is queued and
        # no frame arrives (ISSUE-019). Here: it blocks until pending jobs are cancelled.
        self.stop_waits_for_jobs = stop_waits_for_jobs
        self.stop_hang = threading.Event()  # set() to let a waiting stop() return
        self.timestamps = timestamps
        self.calls: list[str] = []
        self.config: dict[str, Any] = {}
        self.requests: list[FakeRequest] = []
        self.jobs: list[FakeJob] = []
        self.delivered: list[FakeRequest] = []
        self.seq = 0
        self.closed = False
        self.drop_metadata_key: str | None = None

    def check_open(self) -> None:
        if self.closed:
            raise RuntimeError("camera is closed")

    def create_video_configuration(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("create")
        self.config = kwargs
        return {"config": kwargs}

    def configure(self, config: dict[str, Any]) -> None:
        self.calls.append("configure")
        if self.fail_on == "configure":
            raise RuntimeError("configure failed")

    def start(self) -> None:
        self.calls.append("start")
        if self.fail_on == "start":
            raise RuntimeError("start failed")

    def _make_request(self) -> FakeRequest:
        w, h = self.config["main"]["size"]
        ts = self.timestamps[self.seq] if self.timestamps else 1_000_000 + self.seq * 8_333_333
        meta = {
            "SensorTimestamp": ts,
            "ExposureTime": 3998,
            "AnalogueGain": 2.0,
            "LensPosition": 8.0,
            "FrameDuration": 8333,
        }
        if self.drop_metadata_key:
            meta.pop(self.drop_metadata_key)
        request = FakeRequest(self, w, h, self.seq, meta)
        self.seq += 1
        self.requests.append(request)
        return request

    def capture_request(self, wait: bool | None = None) -> FakeJob:
        assert wait is False
        self.check_open()
        self.calls.append("capture_request")
        if self.fail_on == "capture":
            raise RuntimeError("capture failed")
        job = FakeJob()
        self.jobs.append(job)
        if not self.stall:
            request = self._make_request()

            def complete() -> None:
                job.request = request
                job.done.set()

            if self.delay:
                threading.Timer(self.delay, complete).start()
            else:
                complete()
        return job

    def wait(self, job: FakeJob, timeout: float | None = None) -> FakeRequest:
        if not job.done.wait(timeout):
            raise TimeoutError
        if job.cancelled:
            raise CancelledError
        assert job.request is not None
        self.delivered.append(job.request)
        return job.request

    def cancel_all_and_flush(self) -> None:
        self.calls.append("cancel_all_and_flush")
        for job in self.jobs:
            if not job.done.is_set():
                job.cancelled = True
                job.done.set()

    def stop(self) -> None:
        self.calls.append("stop")
        if self.stop_waits_for_jobs and any(not job.done.is_set() for job in self.jobs):
            self.stop_hang.wait(30)
        if self.cancel_on_stop:
            for job in self.jobs:
                if not job.done.is_set():
                    job.cancelled = True
                    job.done.set()

    def close(self) -> None:
        self.calls.append("close")
        self.closed = True

    # --- P1-T6: encoder and still (Picamera2 0.3.39 API shape) ---------------------

    @property
    def encoders(self) -> set[Any]:
        return self._encoders

    _encoders: set[Any] = set()  # noqa: RUF012 - replaced per instance in start_encoder

    def start_encoder(self, encoder: Any, output: Any) -> None:
        self.check_open()
        self.calls.append("start_encoder")
        if self.fail_on == "encoder":
            raise RuntimeError("encoder failed")
        self._encoders = self._encoders | {encoder}
        output.stream.write(b"ts-start;")

    def stop_encoder(self, encoders: Any = None) -> None:
        self.calls.append("stop_encoder")
        stopping = set(self._encoders) if encoders is None else {encoders}
        for encoder in stopping:
            encoder.output.stream.write(b"ts-end;")
        self._encoders = self._encoders - stopping

    def create_still_configuration(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("create_still")
        self.still_config = kwargs
        return {"still": kwargs}

    def switch_mode_and_capture_request(self, config: dict[str, Any], wait: Any = None) -> FakeJob:
        assert wait is False
        self.check_open()
        self.calls.append("switch_mode_and_capture_request")
        if self.fail_on == "still":
            raise RuntimeError("still failed")
        job = FakeJob()
        self.jobs.append(job)
        if not self.stall:
            w, h = config["still"]["main"]["size"]
            ts = 1_000_000 + self.seq * 8_333_333 + 1
            job.request = FakeRequest(self, w, h, 99, {"SensorTimestamp": ts, "ExposureTime": 1})
            self.requests.append(job.request)
            job.done.set()
        return job


class FakeEncoder:
    def __init__(self, settings: Any, stream: Any) -> None:
        self.settings = settings
        self.output = FakeOutput(stream)


class FakeOutput:
    def __init__(self, stream: Any) -> None:
        self.stream = stream


def _fake_encoder(settings: Any, stream: Any) -> tuple[Any, Any]:
    encoder = FakeEncoder(settings, stream)
    return encoder, encoder.output


def _source(fake: FakePicamera2, **kwargs: Any) -> Picamera2Source:
    return Picamera2Source(PROFILE, camera_factory=lambda: fake, **kwargs)


def _read_in_thread(source: Picamera2Source, timeout: float = 10) -> tuple:
    errors: list[BaseException] = []

    def reader() -> None:
        try:
            source.read(timeout=timeout)
        except BaseException as exc:  # noqa: BLE001 - collected for the assert
            errors.append(exc)

    thread = threading.Thread(target=reader)
    thread.start()
    return thread, errors


# --- basic behaviour ----------------------------------------------------------------


def test_is_a_camera_source_with_requested_info_before_start() -> None:
    source = _source(FakePicamera2())
    assert isinstance(source, CameraSource)
    assert (source.info.width, source.info.height, source.info.fps) == (1536, 864, 120.0)
    assert source.info.name == "picamera2:eye-120"


def test_start_configures_mode_output_buffers_and_controls() -> None:
    fake = FakePicamera2()
    with _source(fake):
        pass
    assert fake.config["main"] == {"size": (1536, 864), "format": "YUV420"}
    assert fake.config["sensor"] == {"output_size": (1536, 864), "bit_depth": 10}
    assert fake.config["buffer_count"] == 6
    assert fake.config["controls"] == PROFILE.libcamera_controls()
    assert fake.calls[:3] == ["create", "configure", "start"]
    assert fake.calls[-2:] == ["stop", "close"]


def test_read_returns_y_plane_timestamp_and_metadata_and_releases_request() -> None:
    fake = FakePicamera2()
    with _source(fake) as source:
        first, second = source.read(), source.read()
    assert first.pixels.shape == (864, 1536)
    assert int(first.pixels[0, 0]) == 0 and int(second.pixels[0, 0]) == 1
    assert not np.any(first.pixels == 7)  # no chroma rows in the Y plane
    assert (first.index, second.index) == (0, 1)
    assert first.sensor_ts_ns == 1_000_000
    assert second.sensor_ts_ns == 1_000_000 + 8_333_333
    assert first.metadata["ExposureTime"] == 3998
    assert all(r.released for r in fake.requests)


def test_info_reports_applied_frame_rate_after_first_frame() -> None:
    with _source(FakePicamera2()) as source:
        source.read()
        assert source.info.fps == pytest.approx(1_000_000 / 8333)


def test_missing_sensor_timestamp_fails_and_still_releases() -> None:
    fake = FakePicamera2()
    fake.drop_metadata_key = "SensorTimestamp"
    with _source(fake) as source, pytest.raises(SourceFailedError, match="SensorTimestamp"):
        source.read()
    assert fake.requests[0].released


def test_timestamp_going_backwards_is_a_failure() -> None:
    fake = FakePicamera2(timestamps=[2_000, 1_000])
    with _source(fake) as source:
        source.read()
        with pytest.raises(SourceFailedError, match="timestamp"):
            source.read()


def test_timeout_raises_and_pending_capture_is_reused() -> None:
    fake = FakePicamera2(stall=True)
    with _source(fake, poll_interval=0.01) as source:
        with pytest.raises(TimeoutError):
            source.read(timeout=0.05)
        with pytest.raises(TimeoutError):
            source.read(timeout=0.05)
    # One pending capture job only: abandoned jobs would hold camera buffers.
    assert fake.calls.count("capture_request") == 1


def test_capture_error_is_a_source_error() -> None:
    fake = FakePicamera2(fail_on="capture")
    with _source(fake) as source, pytest.raises(SourceFailedError, match="capture"):
        source.read()


# --- start / stop races (ISSUE-016) -------------------------------------------------------


def test_stop_before_start_makes_start_fail_without_opening() -> None:
    opened: list[int] = []
    source = Picamera2Source(PROFILE, camera_factory=lambda: opened.append(1) or FakePicamera2())
    source.stop()
    with pytest.raises(SourceNotStartedError, match="single-use"):
        source.start()
    assert opened == []


def test_stop_while_camera_is_opening_releases_it() -> None:
    fake = FakePicamera2()
    opening = threading.Event()
    proceed = threading.Event()

    def slow_factory() -> FakePicamera2:
        opening.set()
        proceed.wait(5)
        return fake

    source = Picamera2Source(PROFILE, camera_factory=slow_factory)
    errors: list[BaseException] = []

    def starter() -> None:
        try:
            source.start()
        except BaseException as exc:  # noqa: BLE001 - collected for the assert
            errors.append(exc)

    thread = threading.Thread(target=starter)
    thread.start()
    assert opening.wait(5)
    source.stop()
    proceed.set()
    thread.join(5)
    assert len(errors) == 1 and isinstance(errors[0], SourceStoppedError)
    assert not source.is_running
    assert fake.closed


def test_stop_from_another_thread_ends_a_blocked_read() -> None:
    fake = FakePicamera2(stall=True)
    source = _source(fake, poll_interval=0.01)
    source.start()
    thread, errors = _read_in_thread(source)
    started = time.monotonic()
    time.sleep(0.05)
    source.stop()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert time.monotonic() - started < 1.0
    assert len(errors) == 1 and isinstance(errors[0], SourceStoppedError)
    assert fake.calls.count("close") == 1


def test_stop_cancelling_the_job_ends_the_read_as_stopped() -> None:
    fake = FakePicamera2(stall=True, cancel_on_stop=True)
    source = _source(fake, poll_interval=0.5)  # longest allowed slice
    source.start()
    thread, errors = _read_in_thread(source)
    time.sleep(0.05)
    source.stop()
    thread.join(timeout=5)
    assert len(errors) == 1 and isinstance(errors[0], SourceStoppedError)


@pytest.mark.parametrize("step", ["configure", "start"])
def test_failed_start_releases_camera(step: str) -> None:
    fake = FakePicamera2(fail_on=step)
    source = _source(fake)
    with pytest.raises(SourceFailedError, match=step), source:
        pytest.fail("body must not run")
    assert fake.closed
    assert not source.is_running


def test_missing_picamera2_is_a_clean_failure() -> None:
    def no_camera() -> Any:
        raise ImportError("No module named 'picamera2'")

    source = Picamera2Source(PROFILE, camera_factory=no_camera)
    with pytest.raises(SourceFailedError, match="picamera2"):
        source.start()
    assert not source.is_running


def test_single_use_and_read_rules() -> None:
    fake = FakePicamera2()
    source = _source(fake)
    with pytest.raises(SourceNotStartedError):
        source.read()
    source.start()
    source.stop()
    source.stop()
    assert fake.calls.count("close") == 1
    with pytest.raises(SourceNotStartedError, match="single-use"):
        source.start()


def test_module_imports_without_picamera2() -> None:
    # The laptop has no picamera2: importing the adapter must still work (lazy import).
    import iriskey.camera.picamera2_source as module

    assert hasattr(module, "Picamera2Source")


# --- review round 2 (ISSUE-016) --------------------------------------------------------


@pytest.mark.parametrize("poll", [0, -1, 0.6])
def test_poll_interval_is_validated(poll: float) -> None:
    with pytest.raises(ValueError, match="poll_interval"):
        _source(FakePicamera2(), poll_interval=poll)


def test_stop_waits_for_a_request_being_copied_and_releases_it_first() -> None:
    fake = FakePicamera2()
    copying, proceed = threading.Event(), threading.Event()
    original = FakeRequest.make_array

    def slow_make_array(self: FakeRequest, name: str) -> np.ndarray:
        copying.set()
        proceed.wait(5)
        return original(self, name)

    source = _source(fake, poll_interval=0.01)
    source.start()
    FakeRequest.make_array = slow_make_array  # type: ignore[method-assign]
    try:
        thread, errors = _read_in_thread(source)
        assert copying.wait(5)
        stopper = threading.Thread(target=source.stop)
        stopper.start()
        time.sleep(0.05)
        assert not fake.closed  # stop() is waiting for the busy reader
        proceed.set()
        stopper.join(5)
        thread.join(5)
    finally:
        FakeRequest.make_array = original  # type: ignore[method-assign]
    assert fake.closed and errors == []
    assert fake.requests[0].released


def test_first_error_wins_over_a_release_error() -> None:
    fake = FakePicamera2()
    originals = (FakeRequest.make_array, FakeRequest.release)

    def bad_make_array(self: FakeRequest, name: str) -> np.ndarray:
        raise RuntimeError("make_array broke")

    def bad_release(self: FakeRequest) -> None:
        raise RuntimeError("release broke")

    FakeRequest.make_array, FakeRequest.release = bad_make_array, bad_release  # type: ignore[method-assign]
    try:
        with _source(fake) as source, pytest.raises(SourceFailedError, match="make_array broke"):
            source.read()
    finally:
        FakeRequest.make_array, FakeRequest.release = originals  # type: ignore[method-assign]


def test_stop_on_the_reader_thread_closes_when_the_read_unwinds() -> None:
    fake = FakePicamera2(stall=True)
    source = _source(fake, poll_interval=0.01)
    original_wait = fake.wait

    def wait_then_stop(job: FakeJob, timeout: float | None = None) -> FakeRequest:
        source.stop()  # like a signal handler on the reader thread
        assert not fake.closed  # deferred: the reader still holds the job
        return original_wait(job, timeout)

    fake.wait = wait_then_stop  # type: ignore[method-assign]
    source.start()
    with pytest.raises(SourceStoppedError):
        source.read(timeout=1)
    assert fake.closed


def test_interrupt_inside_read_still_releases_the_camera() -> None:
    fake = FakePicamera2(stall=True)

    def interrupted(job: FakeJob, timeout: float | None = None) -> FakeRequest:
        raise KeyboardInterrupt

    fake.wait = interrupted  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt), _source(fake) as source:
        source.read(timeout=1)
    assert fake.closed


def test_stop_fallback_closes_a_stuck_reader_and_read_reports_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import iriskey.camera.picamera2_source as module

    monkeypatch.setattr(module, "STOP_WAIT_S", 0.1)
    fake = FakePicamera2()
    stuck, proceed = threading.Event(), threading.Event()
    original = FakeRequest.make_array

    def stuck_make_array(self: FakeRequest, name: str) -> np.ndarray:
        stuck.set()
        proceed.wait(5)
        return original(self, name)  # camera is closed by now: raises

    source = _source(fake, poll_interval=0.01)
    source.start()
    FakeRequest.make_array = stuck_make_array  # type: ignore[method-assign]
    try:
        thread, errors = _read_in_thread(source)
        assert stuck.wait(5)
        source.stop()
        assert fake.closed
        proceed.set()
        thread.join(5)
    finally:
        FakeRequest.make_array = original  # type: ignore[method-assign]
    assert len(errors) == 1 and isinstance(errors[0], SourceStoppedError)


# --- P1-T3: busy camera ---------------------------------------------------------------


def _busy_factory() -> FakePicamera2:
    # Picamera2 0.3.39 on the Pi, camera held by rpicam-hello (physical camera, P1-T3).
    try:
        raise RuntimeError("Failed to acquire camera: Device or resource busy")
    except RuntimeError as cause:
        raise RuntimeError("Camera __init__ sequence did not complete.") from cause


def test_libcamera_busy_is_a_camera_busy_error() -> None:
    source = Picamera2Source(PROFILE, camera_factory=_busy_factory)
    with pytest.raises(CameraBusyError, match="another process"):
        source.start()
    assert not source.is_running


def test_other_open_errors_are_not_busy() -> None:
    def broken() -> FakePicamera2:
        raise RuntimeError("Camera __init__ sequence did not complete.")

    with pytest.raises(SourceFailedError) as info:
        Picamera2Source(PROFILE, camera_factory=broken).start()
    assert not isinstance(info.value, CameraBusyError)
    assert "did not complete" in str(info.value)


@pytest.mark.parametrize(
    "message",
    [
        'No camera number 0 found - use "rpicam-hello --list-cameras" to check connected cameras',
        "Camera(s) not found (Do not forget to disable legacy camera with raspi-config).",
    ],
)
def test_no_camera_detected_says_how_to_fix_it(message: str) -> None:
    """ISSUE-003: the Picamera2 0.3.39 messages when no CSI camera was found at boot."""

    def missing() -> FakePicamera2:
        try:
            raise RuntimeError(message)
        except RuntimeError as cause:
            raise RuntimeError("Camera __init__ sequence did not complete.") from cause

    with pytest.raises(SourceFailedError, match="no camera detected: power off, reseat") as info:
        Picamera2Source(PROFILE, camera_factory=missing).start()
    assert not isinstance(info.value, CameraBusyError)


# --- ISSUE-019: closing never hangs; a failed open does not poison the process -------


def test_close_cancels_a_pending_capture_so_stop_does_not_wait_for_a_frame() -> None:
    fake = FakePicamera2(stall=True, stop_waits_for_jobs=True)
    source = _source(fake, poll_interval=0.01)
    source.start()
    with pytest.raises(TimeoutError):
        source.read(timeout=0.05)  # leaves the capture job pending, like the Pi run
    t0 = time.monotonic()
    source.stop()
    assert time.monotonic() - t0 < 1.0
    assert fake.closed
    assert fake.calls.index("cancel_all_and_flush") < fake.calls.index("stop")


def test_stop_reports_a_camera_that_does_not_close_in_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import iriskey.camera.picamera2_source as module

    monkeypatch.setattr(module, "CLOSE_WAIT_S", 0.2)
    fake = FakePicamera2(stall=True, stop_waits_for_jobs=True)
    fake.cancel_all_and_flush = lambda: None  # type: ignore[method-assign]  # cancel fails
    source = _source(fake, poll_interval=0.01)
    source.start()
    try:
        with pytest.raises(TimeoutError):
            source.read(timeout=0.05)
        t0 = time.monotonic()
        with pytest.raises(SourceFailedError, match="did not close within"):
            source.stop()
        assert time.monotonic() - t0 < 2.0
        with pytest.raises(CameraCloseError):
            source.stop()  # permanent: a later stop() never pretends the camera is free
    finally:
        fake.stop_hang.set()


class _FakeManager:
    def __init__(self, cameras: dict[int, Any]) -> None:
        self._lock = threading.Lock()
        self.cameras = cameras
        self._cms: Any = object()


def _fake_picamera2_module(manager: _FakeManager) -> Any:
    module = type(sys)("picamera2")
    module.Picamera2 = type("Picamera2", (), {"_cm": manager})  # type: ignore[attr-defined]
    return module


@pytest.fixture
def tested_picamera2(monkeypatch: pytest.MonkeyPatch) -> None:
    import iriskey.camera.picamera2_source as module

    monkeypatch.setattr(module, "_picamera2_version", lambda: module.PICAMERA2_TESTED)


def test_failed_open_drops_the_cached_camera_manager(
    monkeypatch: pytest.MonkeyPatch, tested_picamera2: None
) -> None:
    manager = _FakeManager(cameras={})
    monkeypatch.setitem(sys.modules, "picamera2", _fake_picamera2_module(manager))
    with pytest.raises(CameraBusyError):
        Picamera2Source(PROFILE, camera_factory=_busy_factory).start()
    assert manager._cms is None


def test_failed_open_keeps_the_manager_while_another_camera_is_open(
    monkeypatch: pytest.MonkeyPatch, tested_picamera2: None
) -> None:
    manager = _FakeManager(cameras={0: object()})
    kept = manager._cms
    monkeypatch.setitem(sys.modules, "picamera2", _fake_picamera2_module(manager))
    with pytest.raises(CameraBusyError):
        Picamera2Source(PROFILE, camera_factory=_busy_factory).start()
    assert manager._cms is kept


def test_open_error_does_not_keep_the_failed_camera_alive() -> None:
    alive: list[weakref.ref[Any]] = []

    class FailingCamera:
        def __init__(self) -> None:
            self.me = self  # a reference cycle, like Picamera2.helpers
            alive.append(weakref.ref(self))
            try:
                raise RuntimeError("Failed to acquire camera: Device or resource busy")
            except RuntimeError as cause:
                raise RuntimeError("Camera __init__ sequence did not complete.") from cause

    with pytest.raises(CameraBusyError) as info:
        Picamera2Source(PROFILE, camera_factory=FailingCamera).start()
    assert info.value.__cause__ is None
    assert info.value.__context__ is None
    gc.collect()
    assert alive[0]() is None


def test_untested_picamera2_version_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    import iriskey.camera.picamera2_source as module

    monkeypatch.setattr(module, "_picamera2_version", lambda: "0.4.0")
    manager = _FakeManager(cameras={})
    kept = manager._cms
    monkeypatch.setitem(sys.modules, "picamera2", _fake_picamera2_module(manager))
    with pytest.raises(CameraBusyError):
        Picamera2Source(PROFILE, camera_factory=_busy_factory).start()
    assert manager._cms is kept


# --- ISSUE-020: ownership enforced; each camera closed once; close failures reported --


def test_real_camera_starts_only_inside_owned_camera() -> None:
    source = Picamera2Source(PROFILE)  # default factory: the real Pi camera
    with pytest.raises(SourceNotStartedError, match="owned_camera"):
        source.start()


@pytest.mark.parametrize("red", [True, False])
def test_red_pictures_come_from_the_red_light_only(
    red: bool, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A39: only the colour matrix of the camera's own tuning is changed, for a red profile."""
    from iriskey.camera.ownership import CameraLock, owned_camera

    made: list[dict[str, Any]] = []

    class Camera(FakePicamera2):
        def __init__(self, tuning: dict[str, Any] | None = None) -> None:
            super().__init__()
            made.append({"tuning": tuning, "camera": self})

        @staticmethod
        def load_tuning_file(name: str) -> dict[str, Any]:
            assert name == "imx708_noir.json"
            ccms = [{"ct": 2500, "ccm": [2.0] * 9}, {"ct": 6000, "ccm": [3.0] * 9}]
            return {"algorithms": [{"rpi.awb": {"x": 1}}, {"rpi.ccm": {"ccms": ccms}}]}

        @staticmethod
        def find_tuning_algo(tuning: dict[str, Any], name: str) -> dict[str, Any]:
            return next(a[name] for a in tuning["algorithms"] if name in a)

    module = type(sys)("picamera2")
    module.Picamera2 = Camera  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "picamera2", module)
    run, procs = tmp_path / "run", tmp_path / "proc"
    run.mkdir(mode=0o700)
    procs.mkdir()
    profile = replace(PROFILE, red_only=red)
    with pytest.raises(SourceNotStartedError, match="owned_camera"):
        Picamera2Source(profile).start()  # a red camera needs the one owner too
    source = Picamera2Source(profile)
    with owned_camera(source, lock=CameraLock(run / "camera.lock"), proc_root=procs) as cam:
        cam.read(timeout=1)
    tuning = made[0]["tuning"]
    controls = made[0]["camera"].config["controls"]
    assert len(made) == 1 and controls.get("AwbEnable", True) is not red
    if not red:
        assert tuning is None
        return
    assert tuning["algorithms"][0] == {"rpi.awb": {"x": 1}}
    for entry in tuning["algorithms"][1]["rpi.ccm"]["ccms"]:
        assert entry["ccm"] == [1.0, 0.0, 0.0] * 3


def test_owner_check_passes_inside_owned_camera(tmp_path: Any) -> None:
    from iriskey.camera.ownership import CameraLock, owned_camera

    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    procs = tmp_path / "proc"
    procs.mkdir()
    fake = FakePicamera2()
    source = Picamera2Source(PROFILE, camera_factory=lambda: fake, require_owner=True)
    with pytest.raises(SourceNotStartedError, match="owned_camera"):
        source.start()  # no owner yet; the source stays unused
    source = Picamera2Source(PROFILE, camera_factory=lambda: fake, require_owner=True)
    with owned_camera(source, lock=CameraLock(run / "camera.lock"), proc_root=procs) as cam:
        assert cam.read(timeout=1).index == 0
    assert fake.closed


def test_a_signal_on_the_way_out_of_read_does_not_leave_the_camera_open(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ISSUE-105: the lock was free while the camera was still open, because stop() waited for a
    read() that had already ended."""
    from iriskey.camera.ownership import CameraLock, owned_camera

    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    procs = tmp_path / "proc"
    procs.mkdir()
    fake = FakePicamera2()
    source = Picamera2Source(PROFILE, camera_factory=lambda: fake, require_owner=True)

    def interrupted() -> None:
        raise KeyboardInterrupt  # as the handler does, before the first line of the real one

    with (
        pytest.raises(KeyboardInterrupt),
        owned_camera(source, lock=CameraLock(run / "camera.lock"), proc_root=procs) as cam,
    ):
        monkeypatch.setattr(source, "_leave_busy", interrupted)
        cam.read(timeout=1)
    assert fake.closed
    CameraLock(run / "camera.lock").acquire()


def test_a_signal_during_the_close_after_a_failed_start_keeps_the_lock(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found by the review of ISSUE-105: a free lock always means a free camera."""
    from iriskey.camera import ownership, picamera2_source
    from iriskey.camera.ownership import CameraLock, owned_camera

    run, procs = tmp_path / "run", tmp_path / "proc"
    run.mkdir(mode=0o700)
    procs.mkdir()

    def interrupted(_camera: Any) -> bool:
        raise KeyboardInterrupt  # the handler, while the camera is still closing

    monkeypatch.setattr(picamera2_source, "_close_camera", interrupted)
    monkeypatch.setattr(ownership, "_kept_locks", [])
    source = Picamera2Source(
        PROFILE, camera_factory=lambda: FakePicamera2(fail_on="start"), require_owner=True
    )
    with (
        pytest.raises((CameraCloseError, KeyboardInterrupt)) as info,
        owned_camera(source, lock=CameraLock(run / "camera.lock"), proc_root=procs),
    ):
        pytest.fail("the camera did not start")
    assert info.type is CameraCloseError  # the caller must know that the camera is not free
    (kept,) = ownership._kept_locks
    assert kept.held
    kept.release()


def test_deferred_close_and_concurrent_stop_close_the_camera_once() -> None:
    fake = FakePicamera2(stall=True)
    source = _source(fake, poll_interval=0.01)
    source.start()
    deferred, go = threading.Event(), threading.Event()
    original_close = fake.close

    def slow_close() -> None:
        time.sleep(0.2)
        original_close()

    def wait_then_stop(job: FakeJob, timeout: float | None = None) -> FakeRequest:
        source.stop()  # on the reader's own thread: close deferred to the unwind
        deferred.set()
        go.wait(5)
        raise TimeoutError

    fake.close = slow_close  # type: ignore[method-assign]
    fake.wait = wait_then_stop  # type: ignore[method-assign]
    reader, errors = _read_in_thread(source, timeout=5)
    assert deferred.wait(5)
    stopper = threading.Thread(target=source.stop)
    stopper.start()
    time.sleep(0.05)  # the second stop() is now waiting for the reader
    go.set()
    reader.join(5)
    stopper.join(5)
    assert fake.calls.count("close") == 1
    assert fake.closed


def test_failed_open_whose_camera_does_not_close_is_a_close_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import iriskey.camera.picamera2_source as module

    monkeypatch.setattr(module, "CLOSE_WAIT_S", 0.2)
    fake = FakePicamera2(fail_on="configure")
    release = threading.Event()
    fake.close = lambda: release.wait(5)  # type: ignore[method-assign, assignment]
    source = _source(fake)
    try:
        with pytest.raises(CameraCloseError, match="configure failed.*did not close"):
            source.start()
        with pytest.raises(CameraCloseError):
            source.stop()  # permanent (ISSUE-022)
    finally:
        release.set()


def test_second_stop_waits_for_a_close_running_on_another_thread() -> None:
    """ISSUE-021: a stop() that finds the camera already taken must wait for that close."""
    fake = FakePicamera2()
    source = _source(fake)
    source.start()
    closing, release = threading.Event(), threading.Event()
    original_close = fake.close

    def slow_close() -> None:
        closing.set()
        release.wait(5)
        original_close()

    fake.close = slow_close  # type: ignore[method-assign]
    first = threading.Thread(target=source.stop)
    first.start()
    assert closing.wait(5)
    threading.Timer(0.3, release.set).start()
    t0 = time.monotonic()
    source.stop()  # must not return before the first close has finished
    assert fake.closed
    assert time.monotonic() - t0 >= 0.25
    first.join(5)


def test_every_stop_reports_a_close_stuck_on_another_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import iriskey.camera.picamera2_source as module

    monkeypatch.setattr(module, "CLOSE_WAIT_S", 0.2)
    fake = FakePicamera2()
    source = _source(fake)
    source.start()
    closing, release = threading.Event(), threading.Event()

    def stuck_close() -> None:
        closing.set()
        release.wait(5)

    fake.close = stuck_close  # type: ignore[method-assign]
    errors: list[BaseException] = []

    def first_stop() -> None:
        try:
            source.stop()
        except BaseException as exc:  # noqa: BLE001 - collected for the assert
            errors.append(exc)

    first = threading.Thread(target=first_stop)
    first.start()
    try:
        assert closing.wait(5)
        with pytest.raises(CameraCloseError):
            source.stop()
        first.join(5)
        assert len(errors) == 1 and isinstance(errors[0], CameraCloseError)
    finally:
        release.set()


def test_stop_inside_this_threads_own_close_does_not_wait_for_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ISSUE-022: a signal handler runs stop() on the reader thread while that thread
    is inside its own deferred close (waiting in _close_camera)."""
    import iriskey.camera.picamera2_source as module

    fake = FakePicamera2(stall=True)
    source = _source(fake, poll_interval=0.01)
    source.start()
    real_close_camera = module._close_camera
    nested: list[float] = []

    def close_camera_with_signal(camera: Any) -> bool:
        t0 = time.monotonic()
        source.stop()  # like a signal handler on this same thread
        nested.append(time.monotonic() - t0)
        return real_close_camera(camera)

    def wait_then_stop(job: FakeJob, timeout: float | None = None) -> FakeRequest:
        source.stop()  # reader thread: close deferred to the unwind
        raise TimeoutError

    monkeypatch.setattr(module, "_close_camera", close_camera_with_signal)
    fake.wait = wait_then_stop  # type: ignore[method-assign]
    with pytest.raises(SourceStoppedError):
        source.read(timeout=1)
    assert nested and nested[0] < 1.0
    assert fake.closed
    source.stop()  # no false CameraCloseError


def test_interrupted_close_is_never_reported_as_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ctrl+C during the close: later stop() calls must not say the camera is free."""
    import iriskey.camera.picamera2_source as module

    fake = FakePicamera2()
    source = _source(fake)
    source.start()

    def interrupted(camera: Any) -> bool:
        raise KeyboardInterrupt

    monkeypatch.setattr(module, "_close_camera", interrupted)
    with pytest.raises(KeyboardInterrupt):
        source.stop()
    with pytest.raises(CameraCloseError):
        source.stop()


def test_a_close_that_fails_is_never_reported_as_closed() -> None:
    """ISSUE-077: the error of ``camera.close()`` was dropped, and the lock was freed (A8)."""
    fake = FakePicamera2()

    def close() -> None:
        raise RuntimeError("Failed to release camera")

    fake.close = close  # type: ignore[method-assign]
    source = _source(fake)
    source.start()
    for _ in range(2):  # permanent
        with pytest.raises(CameraCloseError):
            source.stop()


def test_two_stops_on_the_reader_thread_still_close_the_camera() -> None:
    """ISSUE-078: the second one (a second Ctrl+C) lost the camera object."""
    fake = FakePicamera2(stall=True)
    source = _source(fake, poll_interval=0.01)
    source.start()

    def wait_then_stop(job: FakeJob, timeout: float | None = None) -> FakeRequest:
        source.stop()
        source.stop()
        raise TimeoutError

    fake.wait = wait_then_stop  # type: ignore[method-assign]
    with pytest.raises(SourceStoppedError):
        source.read(timeout=1)
    assert fake.closed


# --- capabilities (P1-T6, A11) ---------------------------------------------------------

STILL = load_profile("full-14")


def _cap_source(fake: FakePicamera2, **kwargs: Any) -> Picamera2Source:
    return Picamera2Source(
        PROFILE,
        camera_factory=lambda: fake,
        still_profile=STILL,
        encoder_factory=_fake_encoder,
        **kwargs,
    )


def test_source_implements_both_capabilities() -> None:
    source = _cap_source(FakePicamera2())
    assert isinstance(source, EncoderCapable)
    assert isinstance(source, StillCapable)


def test_encoder_writes_into_the_callers_stream_and_stops_by_handle() -> None:
    fake = FakePicamera2()
    out = io.BytesIO()
    with _cap_source(fake) as source:
        handle = source.start_encoder(EncoderSettings(bitrate=1_000_000, frame_skip=3), out)
        assert source.encoders_running == 1
        with pytest.raises(CapabilityError, match="at most 1"):
            source.start_encoder(EncoderSettings(), io.BytesIO())
        source.read(timeout=1)
        source.stop_encoder(handle)
        assert source.encoders_running == 0
        source.stop_encoder(handle)  # no-op
    assert out.getvalue() == b"ts-start;ts-end;"
    assert not out.closed  # the caller owns and closes the stream


def test_two_encoders_when_allowed() -> None:
    fake = FakePicamera2()
    a, b = io.BytesIO(), io.BytesIO()
    with _cap_source(fake, max_encoders=2) as source:
        ha = source.start_encoder(EncoderSettings(), a)
        hb = source.start_encoder(EncoderSettings(), b)
        assert ha != hb and source.encoders_running == 2
        source.stop_encoder(ha)
        assert source.encoders_running == 1
    assert a.getvalue() == b"ts-start;ts-end;"
    assert b.getvalue() == b"ts-start;ts-end;"  # the close stopped the second one


def test_encoder_start_failure_is_a_capability_error() -> None:
    """The camera is fine: the capture loop must not end (ISSUE-024)."""
    fake = FakePicamera2(fail_on="encoder")
    with _cap_source(fake) as source:
        with pytest.raises(CapabilityError, match="encoder"):
            source.start_encoder(EncoderSettings(), io.BytesIO())
        assert source.encoders_running == 0
        source.read(timeout=1)


def test_stop_finishes_a_running_video() -> None:
    """A signal or failure stops the camera: the encoders are stopped first."""
    fake = FakePicamera2()
    out = io.BytesIO()
    source = _cap_source(fake)
    source.start()
    handle = source.start_encoder(EncoderSettings(), out)
    source.stop()
    assert fake.calls.index("stop_encoder") < fake.calls.index("stop")
    assert out.getvalue() == b"ts-start;ts-end;"
    assert source.encoders_running == 0
    source.stop_encoder(handle)  # after the close: no-op


def test_max_encoders_is_validated() -> None:
    with pytest.raises(ValueError):
        _cap_source(FakePicamera2(), max_encoders=0)


def test_still_returns_the_full_y_plane_and_switches_back() -> None:
    fake = FakePicamera2()
    with _cap_source(fake) as source:
        source.read(timeout=1)
        still = source.capture_still(timeout=2)
        assert (still.width, still.height) == (4608, 2592)
        assert still.index == 0
        assert int(still.pixels[0, 0]) == 99 and not still.pixels.flags.writeable
        assert fake.requests[-1].released
        assert source.capture_still(timeout=2).index == 1
        source.read(timeout=1)  # video continues after the still
    assert fake.still_config["main"]["size"] == (4608, 2592)


def test_still_without_still_profile_or_while_encoding_is_refused() -> None:
    with _source(FakePicamera2()) as plain, pytest.raises(CapabilityError, match="still_profile"):
        plain.capture_still(timeout=1)
    with _cap_source(FakePicamera2()) as source:
        source.start_encoder(EncoderSettings(), io.BytesIO())
        with pytest.raises(CapabilityError, match="video"):
            source.capture_still(timeout=1)


def test_still_cancels_a_pending_capture_first() -> None:
    fake = FakePicamera2(delay=0.5)
    with _cap_source(fake) as source:
        with pytest.raises(TimeoutError):
            source.read(timeout=0.05)  # leaves a pending job
        fake.delay = 0.0
        source.capture_still(timeout=2)
        assert "cancel_all_and_flush" in fake.calls


def test_still_that_never_finishes_is_a_camera_failure() -> None:
    fake = FakePicamera2()
    with _cap_source(fake) as source:
        fake.stall = True
        with pytest.raises(SourceFailedError, match="did not finish"):
            source.capture_still(timeout=0.2)


def test_still_failure_is_a_source_failure() -> None:
    with _cap_source(FakePicamera2(fail_on="still")) as source:
        with pytest.raises(SourceFailedError, match="still capture failed"):
            source.capture_still(timeout=1)


def test_capabilities_need_a_started_source() -> None:
    source = _cap_source(FakePicamera2())
    with pytest.raises(SourceNotStartedError):
        source.capture_still(timeout=1)
    with pytest.raises(SourceNotStartedError):
        source.start_encoder(EncoderSettings(), io.BytesIO())


@pytest.mark.parametrize(
    "kwargs", [{"bitrate": 1}, {"bitrate": 10**9}, {"frame_skip": 0}, {"frame_skip": True}]
)
def test_encoder_settings_are_validated(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        EncoderSettings(**kwargs)


def test_failed_encoder_stop_keeps_the_handle() -> None:
    """ISSUE-024: the count stays honest, so no second encoder or still is allowed."""
    fake = FakePicamera2()
    with _cap_source(fake) as source:
        handle = source.start_encoder(EncoderSettings(), io.BytesIO())
        real_stop = fake.stop_encoder

        def failing_stop(encoders: Any = None) -> None:
            raise RuntimeError("v4l2 says no")

        fake.stop_encoder = failing_stop  # type: ignore[method-assign]
        with pytest.raises(CapabilityError, match="stopping"):
            source.stop_encoder(handle)
        assert source.encoders_running == 1
        with pytest.raises(CapabilityError):
            source.capture_still(timeout=1)
        fake.stop_encoder = real_stop  # type: ignore[method-assign]
        source.stop_encoder(handle)
        assert source.encoders_running == 0


# --- P2-T2: controls at run time (A11 ControlCapable) --------------------------------


class ControlFake(FakePicamera2):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.controls: list[dict[str, Any]] = []

    def set_controls(self, controls: dict[str, Any]) -> None:
        self.check_open()
        self.calls.append("set_controls")
        if self.fail_on == "controls":
            raise RuntimeError("control failed")
        self.controls.append(dict(controls))


def test_set_controls_passes_validated_controls_to_the_camera() -> None:
    fake = ControlFake()
    source = _source(fake)
    with source:
        source.set_controls({"ExposureTime": 2000.0, "LensPosition": 10.0})
    assert fake.controls == [{"ExposureTime": 2000, "LensPosition": 10.0}]


def test_set_controls_refuses_an_exposure_longer_than_the_frame() -> None:
    fake = ControlFake()
    source = _source(fake)  # eye-120: 8333 us frame
    with source, pytest.raises(ValueError, match="frame"):
        source.set_controls({"ExposureTime": 9000})
    assert fake.controls == []


def test_a_failed_set_controls_is_a_capability_error() -> None:
    fake = ControlFake(fail_on="controls")
    source = _source(fake)
    with source:
        with pytest.raises(CapabilityError, match="controls"):
            source.set_controls({"AnalogueGain": 4.0})
        source.read(timeout=1)  # the camera itself is fine


def test_set_controls_needs_a_running_source() -> None:
    source = _source(ControlFake())
    with pytest.raises(SourceNotStartedError):
        source.set_controls({"AnalogueGain": 4.0})


def test_manual_exposure_while_auto_exposure_is_on_is_refused_across_requests() -> None:
    """Architecture review (A20): with AE on, libcamera ignores a lone ExposureTime, so
    a request without AeEnable=False would report a change that never happens."""
    fake = ControlFake()
    source = Picamera2Source(load_profile("eye-60-auto"), camera_factory=lambda: fake)
    with source:
        with pytest.raises(ValueError, match="auto exposure is on"):
            source.set_controls({"ExposureTime": 2000})
        with pytest.raises(ValueError, match="AeEnable"):
            source.set_controls({"AnalogueGain": 2.0, "AeEnable": True})
        source.set_controls({"AeEnable": False, "ExposureTime": 2000})
        source.set_controls({"AnalogueGain": 2.0})  # AE is off now
        source.set_controls({"AeEnable": True})
        with pytest.raises(ValueError, match="auto exposure is on"):
            source.set_controls({"AnalogueGain": 4.0})
        source.set_controls({"LensPosition": 8.0})  # focus is fine with AE on
    assert fake.controls == [
        {"AeEnable": False, "ExposureTime": 2000},
        {"AnalogueGain": 2.0},
        {"AeEnable": True},
        {"LensPosition": 8.0},
    ]
