"""The sounds of ``alarm_receiver.py`` (standard library only, no sound files needed).

``Siren`` repeats the alarm sound until somebody stops it. It has its own thread, so a slow or
broken sound output never keeps a message waiting. There are never two sounds at once: a second
alarm only lets the first sound go on, and an alarm cuts off the short sounds.

Windows plays with ``winsound``. Linux (the Raspberry Pi) uses ``aplay`` or ``pw-play``, macOS
``afplay``. **A muted or unplugged speaker looks like a working one** to every program: listen to
the short beep when the receiver starts.
"""

from __future__ import annotations

import array
import contextlib
import math
import shutil
import subprocess
import sys
import threading
import time
import wave
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

RATE = 22_050
LOUD = 0.9  # of the largest possible value; the volume is set on the computer
FADE_S = 0.005  # no clicks
ALARM, TROUBLE, BEEP = "alarm", "trouble", "beep"
TONES = {  # (Hz, seconds); 0 Hz: silence
    ALARM: ((960, 0.25), (1280, 0.25)) * 3 + ((0, 0.2),),
    TROUBLE: ((440, 0.25), (0, 0.15), (330, 0.5)),
    BEEP: ((880, 0.25),),
}
AGAIN_S = 1.0  # after a sound that did not work
HANGS_S = 5.0  # a player that needs this much longer than its sound is stuck


@dataclass(frozen=True)
class Sound:
    path: Path
    seconds: float


Play = Callable[[Sound, threading.Event], bool]  # False: it could not be played


def make_sounds(folder: Path, own_alarm: Path | None = None) -> dict[str, Sound]:
    """Writes the three sounds into ``folder``, which must stay: it is read for every sound.
    ``own_alarm``: a WAV file instead of the siren, copied into the folder too; ``ValueError`` or
    ``OSError`` when it cannot be used."""
    folder.mkdir(mode=0o700, exist_ok=True)
    sounds = {}
    for name, tones in TONES.items():
        path = folder / f"{name}.wav"
        samples = array.array("h")
        for hertz, seconds in tones:
            count = round(seconds * RATE)
            for i in range(count):
                edge = min(1.0, i / (FADE_S * RATE), (count - i) / (FADE_S * RATE))
                samples.append(
                    round(32767 * LOUD * edge * math.sin(2 * math.pi * hertz * i / RATE))
                )
        with wave.open(str(path), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(RATE)
            out.writeframes(samples.tobytes())
        sounds[name] = Sound(path, len(samples) / RATE)
    if own_alarm is not None:
        seconds = _length(own_alarm)
        shutil.copyfile(own_alarm, sounds[ALARM].path)
        sounds[ALARM] = Sound(sounds[ALARM].path, seconds)
    return sounds


def _length(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as wav:
            seconds = wav.getnframes() / wav.getframerate()
    except (wave.Error, EOFError, ZeroDivisionError):
        raise ValueError(f"{path.name} is not a WAV file that can be used") from None
    if not 0.2 <= seconds <= 60:
        raise ValueError(f"{path.name} must be 0.2 to 60 seconds long")
    return seconds


def player(device: str = "") -> Play | None:
    """How this computer plays a sound; None: no way found. ``device``: only for ``aplay``, a name
    from ``aplay -L``, for example ``plughw:CARD=Headphones``."""
    if sys.platform == "win32":
        return _windows
    for name in ("aplay", "pw-play", "afplay"):
        program = shutil.which(name)
        if program is None or (device and name != "aplay"):
            continue
        extra = ["-q", *(["-D", device] if device else [])] if name == "aplay" else []
        return lambda sound, stop: _program([program, *extra], sound, stop)  # noqa: B023 - returned
    return None


def _windows(sound: Sound, stop: threading.Event) -> bool:
    import winsound

    how = winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
    try:
        winsound.PlaySound(str(sound.path), how)
        stop.wait(sound.seconds)
        winsound.PlaySound(None, 0)
    except RuntimeError:
        return False
    return True


def _program(command: list[str], sound: Sound, stop: threading.Event) -> bool:
    try:
        process = subprocess.Popen(  # noqa: S603 - a fixed program, no shell
            [*command, str(sound.path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return False
    until = time.monotonic() + sound.seconds + HANGS_S
    while process.poll() is None:
        if stop.wait(0.02) or time.monotonic() > until:
            process.kill()
            process.wait()
            return stop.is_set()
    return process.returncode == 0


class Siren:
    def __init__(
        self,
        sounds: Mapping[str, Sound],
        play: Play,
        *,
        limit_s: float = 0.0,
        problem: Callable[[], None] = lambda: None,
    ) -> None:
        """``limit_s``: the alarm sound ends by itself after this time (0: never). ``problem``:
        called when a sound does not work, once until one works again; it must not block."""
        self._sounds, self._play, self._limit, self._problem = sounds, play, limit_s, problem
        self._changed = threading.Condition()
        self._cut = threading.Event()  # ends the sound that plays now
        self._ringing = self._busy = self._closed = self._broken = False
        self._until = math.inf
        self._once = ""
        self._thread = threading.Thread(target=self._work, name="sound", daemon=True)
        self._thread.start()

    @property
    def ringing(self) -> bool:
        with self._changed:
            return self._ringing

    def ring(self) -> None:
        """The alarm, until ``stop``. Called again, it only starts the time limit anew."""
        with self._changed:
            self._until = time.monotonic() + self._limit if self._limit else math.inf
            if not self._ringing:
                self._ringing = True
                self._wake()

    def once(self, name: str) -> None:
        """One short sound; nothing while the alarm sounds."""
        with self._changed:
            if not self._ringing:
                self._once = name
                self._changed.notify_all()

    def stop(self) -> None:
        with self._changed:
            self._ringing, self._once = False, ""
            self._wake()

    def close(self) -> None:
        with self._changed:
            self._closed = True
            self._wake()
        self._thread.join(HANGS_S)

    def wait_quiet(self, seconds: float) -> bool:
        """Until nothing sounds any more; False: it still does."""
        with self._changed:
            return self._changed.wait_for(
                lambda: not (self._ringing or self._once or self._busy), seconds
            )

    def _wake(self) -> None:
        self._cut.set()
        self._changed.notify_all()

    def _work(self) -> None:
        while True:
            with self._changed:
                self._busy = False
                self._changed.notify_all()
                self._changed.wait_for(lambda: self._ringing or self._once or self._closed)
                if self._closed:
                    return
                if self._ringing and time.monotonic() >= self._until:
                    self._ringing = False
                    continue
                name = ALARM if self._ringing else self._once
                self._once = ""
                self._busy = True
                self._cut.clear()
            try:
                worked = self._play(self._sounds[name], self._cut)
            except Exception:  # noqa: BLE001 - whatever it is, the next try comes
                worked = False
            if worked:
                self._broken = False
                continue
            if not self._broken:
                self._broken = True
                with contextlib.suppress(Exception):  # this thread must go on in any case
                    self._problem()
            self._cut.wait(AGAIN_S)
