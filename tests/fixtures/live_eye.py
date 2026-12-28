"""A drawn eye in front of a simulated camera, for the live path (Sprint 14).

``LiveEye`` makes frames on its own clock: the pupil reacts to ``flash()`` like the
``synth_plr`` model, and a ``script`` can move, blur, hide or replace the eye over time.
``LiveEyeCamera`` gives the same frames in real time as a ``CameraSource``.

Evidence: **synthetic**.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace

import cv2
import numpy as np

from fixtures.eye_cache import drawn_eye, with_noise
from fixtures.synth_eye import EyeParams
from fixtures.synth_plr import PlrParams, model
from iriskey.camera.source import (
    CameraSource,
    SourceInfo,
    SourceNotStartedError,
    SourceStoppedError,
)
from iriskey.core.frame import Frame
from iriskey.modules.eye.calibration import scale_for

W, H = 1536, 864
SCALE = scale_for(W, 125.0)
REFLEX = PlrParams(bpd=5.0, ca=1.2)
METADATA = {"ExposureTime": 3995, "AnalogueGain": 2.0}  # eye-60, as the sensor rounds it


@dataclass(frozen=True)
class Scene:
    """What is in front of the camera at one moment."""

    person: int | None = 7  # None: nobody
    size: float = 1.0  # x the iris size at the rig distance (closer = larger)
    dx: float = 0.0  # px, whole eye
    blur: float = 0.8
    reflex: bool = True  # False: a print or a screen
    lid: float | None = None  # upper lid, px from the iris centre
    level: int | None = None  # a flat picture of this grey level
    look: float = (
        0.0  # degrees the eye turns to the right side of the person (= left in the picture)
    )
    up: float = 0.0  # degrees it turns up


Script = Callable[[float], Scene]


def draw(scene: Scene, pupil_mm: float) -> np.ndarray:
    if scene.level is not None:
        return np.full((H, W), scene.level, np.uint8)
    if scene.person is None:
        return np.full((H, W), 128, np.uint8)
    px = round(pupil_mm * SCALE.px_per_mm * scene.size * 2) / 2  # 0.5 px steps (cached)
    img = drawn_eye(
        EyeParams(
            iris_pattern=scene.person,
            iris_texture=14.0,
            noise_sigma=0.0,
            pupil_axes=(px, px),
            iris_diameter=166.0 * scene.size,
            blur_sigma=scene.blur,
            upper_lid=scene.lid,
        )
    )
    if scene.look or scene.up:
        img = turned(img, scene.look, scene.size, scene.up)
    return np.roll(img, round(scene.dx), axis=1) if scene.dx else img


PUPIL_FROM_CENTRE_MM = 9.8  # the pupil lies this far in front of the centre the eye turns around


def turned(img: np.ndarray, degrees: float, size: float = 1.0, up: float = 0.0) -> np.ndarray:
    """The eye turned sideways or up: it moves, and it gets narrower in that direction (simple
    model, no cornea; the lids turn along, see ``turned_eye`` for a better one)."""
    rows = []
    for i, (angle, middle) in enumerate(((degrees, W / 2), (up, H / 2))):
        a = np.radians(angle)
        narrow = float(np.cos(a))
        moved = -PUPIL_FROM_CENTRE_MM * float(np.sin(a)) * SCALE.px_per_mm * size
        rows.append([narrow * (i == 0), narrow * (i == 1), middle * (1 - narrow) + moved])
    m = np.array(rows)
    return cv2.warpAffine(img, m, (W, H), borderMode=cv2.BORDER_REPLICATE)


def draw_before(scene: Scene, *, reflex: bool = False) -> None:
    """Make the drawings now. The first one of each size takes 0.5 to 0.9 s on the Pi; while an
    infrared pulse runs, that long without a frame switches the light off (as it should)."""
    sizes = np.arange(REFLEX.bpd - REFLEX.ca - 0.1, REFLEX.bpd + 0.05, 0.02) if reflex else ()
    for mm in {round(float(v), 2) for v in (*sizes, REFLEX.bpd)}:
        draw(scene, mm)


class LiveEye:
    def __init__(
        self,
        script: Script | None = None,
        *,
        fps: float = 30.0,
        seconds: float = 60.0,
        start_ns: int = 7_000_000_000,
        lost: Callable[[int], bool] = lambda _i: False,
        lamp: Callable[[], bool] | None = None,
    ) -> None:
        """``lamp``: the only light there is (infrared in a dark room). None: room light."""
        self._script = script or (lambda _t: Scene())
        self.fps = fps
        self._count = int(seconds * fps)
        self._start = start_ns
        self._lost = lost
        self.lamp = lamp
        self.lit: list[tuple[int, bool]] = []  # (time, lamp) of every picture
        self.now = start_ns
        self.onset: int | None = None
        self.flashes = 0
        self._rng = np.random.default_rng(1)

    def flash(self) -> int:
        self.flashes += 1
        self.onset = self.now + 3_000_000
        return self.onset

    def picture(self, ts_ns: int) -> np.ndarray:
        on = self.lamp is None or self.lamp()
        self.lit.append((ts_ns, on))
        if not on:
            return with_noise(np.full((H, W), 4, np.uint8), self._rng)
        scene = self._script((ts_ns - self._start) / 1e9)
        mm = REFLEX.bpd
        if self.onset is not None and scene.reflex:
            mm = float(model(np.array([(ts_ns - self.onset) / 1e9]), REFLEX)[0])
        return with_noise(draw(scene, mm), self._rng)

    def __iter__(self) -> Iterator[Frame]:
        for i in range(self._count):
            if self._lost(i):
                continue
            self.now = self._start + round(i * 1e9 / self.fps)
            yield Frame(i, self.now, self.picture(self.now), METADATA)


def only(**changes: object) -> Script:
    """The same scene all the time."""
    scene = replace(Scene(), **changes)  # type: ignore[arg-type]
    return lambda _t: scene


class LiveEyeCamera(CameraSource):
    """The drawn eye in real time on the monotonic clock. It sees a GPIO pin: ``lit``
    returns the time the LED went on, or None."""

    def __init__(
        self,
        lit: Callable[[], int | None],
        script: Script | None = None,
        lamp: Callable[[], bool] | None = None,
    ) -> None:
        self._info = SourceInfo("drawn-eye", W, H, 30.0)
        self._lamp = lamp
        self._lit = lit
        self._script = script
        self._running = False
        self._eye: LiveEye | None = None
        self._i = 0
        self.metadata: dict[str, object] = dict(METADATA)

    @property
    def info(self) -> SourceInfo:
        return self._info

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        self._running = True
        draw_before(self._script(0.0) if self._script else Scene())
        self._start = time.monotonic_ns()
        self._eye = LiveEye(self._script, start_ns=self._start, lamp=self._lamp)

    def stop(self) -> None:
        self._running = False

    def read(self, timeout: float | None = None) -> Frame:
        if self._eye is None:
            raise SourceNotStartedError("start() first")
        due = self._start + round(self._i * 1e9 / self._info.fps)
        while time.monotonic_ns() < due:
            if not self._running:
                raise SourceStoppedError("stopped")
            time.sleep(0.002)
        self._eye.onset = self._lit()
        frame = Frame(self._i, due, self._eye.picture(due), self.metadata)
        self._i += 1
        return frame
