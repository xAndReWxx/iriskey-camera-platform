"""The camera picture for the person who helps with the aiming (test tools only).

A small MJPEG stream on 127.0.0.1 of the Pi, to be seen through an SSH tunnel::

    ssh -L 8092:127.0.0.1:8092 <user>@<pi> ...      then http://127.0.0.1:8092/<token>

in a **browser** (VLC falls behind on such a stream). The address holds a random token, because
every program on the Pi can open a local port. The picture is never stored, and a viewer that does
not read only misses pictures: the camera never waits.

The platform's own preview (``sinks.PreviewStream``) sends H.264 video with a login. This one is for
a wide picture that the video encoder cannot take, and for drawing on it.
"""

from __future__ import annotations

import http.server
import threading
import time

import cv2
import numpy as np

from iriskey.camera.capture import CaptureManager
from iriskey.core.bus import BusClosedError

PORT = 8092
SIZE = (768, 432)
EVERY_S = 0.045  # at most about 20 pictures a second
QUALITY = 65
MAX_VIEWERS = 4
GREEN, ORANGE, GREY, WHITE = (0, 220, 0), (0, 160, 255), (200, 200, 200), (255, 255, 255)
Eye = tuple[float, float, float, bool]  # x, y, iris width (px of the camera), good size


class LiveView:
    def __init__(self, manager: CaptureManager, token: str, port: int = PORT) -> None:
        if len(token) < 16:
            raise ValueError("the token must have at least 16 characters")
        self._frames = manager.bus.subscribe("live-view", "latest")
        self._news = threading.Condition()
        self._jpeg, self._count, self._open = b"", 0, True
        self._eye: Eye | None = None
        self._covered = False
        self._places = threading.BoundedSemaphore(MAX_VIEWERS)
        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", port), _page(self, token))
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        for work in (self._server.serve_forever, self._draw):
            threading.Thread(target=work, name="live-view", daemon=True).start()

    def show(self, eye: Eye | None) -> None:
        """Where the eye is now."""
        self._eye = eye

    def cover(self, on: bool) -> None:
        """A grey picture instead of the camera (``alarm_live.py``: nobody beside the screen may see
        where the eye looks)."""
        self._covered = on

    def close(self) -> None:
        with self._news:
            self._open = False
            self._news.notify_all()
        self._server.shutdown()
        self._server.server_close()
        self._frames.close()

    def wait(self, last: int) -> tuple[int, bytes] | None:
        """The next picture after number ``last``; None: closed."""
        with self._news:
            self._news.wait_for(lambda: self._count != last or not self._open)
            return (self._count, self._jpeg) if self._open else None

    def _draw(self) -> None:
        due = 0.0
        while self._open:
            try:
                frame = self._frames.get(timeout=1.0)
            except TimeoutError:
                continue
            except BusClosedError:
                return
            if time.monotonic() < due:
                continue
            due = time.monotonic() + EVERY_S
            covered = self._covered
            jpeg = COVER if covered else picture(frame.pixels, self._eye)
            if covered != self._covered:  # covered while this picture was drawn
                continue
            with self._news:
                self._jpeg, self._count = jpeg, self._count + 1
                self._news.notify_all()


def picture(pixels: np.ndarray, eye: Eye | None) -> bytes:
    """The small picture with a target in the middle and a circle on the eye, as JPEG."""
    small = cv2.resize(pixels[::2, ::2], SIZE, interpolation=cv2.INTER_AREA)
    out = cv2.cvtColor(small, cv2.COLOR_GRAY2BGR)
    kx, ky = SIZE[0] / pixels.shape[1], SIZE[1] / pixels.shape[0]
    middle = (SIZE[0] // 2, SIZE[1] // 2)
    cv2.drawMarker(out, middle, GREY, cv2.MARKER_CROSS, 30, 1)
    if eye is not None:
        x, y, iris, good = eye
        spot = (round(x * kx), round(y * ky))
        cv2.circle(out, spot, max(3, round(iris / 2 * kx)), GREEN if good else ORANGE, 2)
    ok, jpeg = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, QUALITY])
    return jpeg.tobytes() if ok else b""


COVER = picture(np.full((SIZE[1], SIZE[0]), 90, np.uint8), None)


def _page(view: LiveView, token: str) -> type[http.server.BaseHTTPRequestHandler]:
    class Page(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            pass  # the address holds the token

        def do_GET(self) -> None:  # noqa: N802 - the name http.server wants
            if self.path.partition("?")[0] != f"/{token}":
                self.send_error(404)
                return
            if not view._places.acquire(blocking=False):
                self.send_error(503)
                return
            try:
                self._pictures()
            except OSError:
                pass  # the viewer is gone
            finally:
                view._places.release()

        def _pictures(self) -> None:
            self.connection.settimeout(10)
            self.send_response(200)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=picture")
            self.end_headers()
            last = -1
            while (news := view.wait(last)) is not None:
                last, jpeg = news
                head = (
                    f"--picture\r\nContent-Type: image/jpeg\r\nContent-Length: {len(jpeg)}\r\n\r\n"
                )
                self.wfile.write(head.encode() + jpeg + b"\r\n")

    return Page
