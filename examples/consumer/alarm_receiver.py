"""A **simulated** receiver for the silent alarm (Sprint 18, S18-T4). For tests, not for real use:
nobody is called and nothing is sent on.

    python examples/consumer/alarm_receiver.py --key-file alarm.key --port 8765

It takes the messages of ``iriskey_alarm.py``, prints ALARM, TROUBLE or TEST, and only then answers,
so a message is never lost between the two. "Nothing" is not printed (``--show-all`` prints it,
to see that a message comes after every attempt). A message that comes twice counts once.
Standard library only.
"""

from __future__ import annotations

import argparse
import socketserver
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path

from iriskey_alarm import (
    MESSAGE_BYTES,
    NETWORK_S,
    NOTHING,
    AlarmError,
    answer_to,
    load_key,
    open_message,
    receive_exactly,
)

MAX_CONNECTIONS = 16
SEEN_LIMIT = 100_000


class Receiver(socketserver.ThreadingTCPServer):
    allow_reuse_address = sys.platform != "win32"  # on Windows it would let two programs listen
    daemon_threads = True

    def __init__(
        self, address: tuple[str, int], key: bytes, show: Callable[[str, int], None]
    ) -> None:
        """``show``: called once for every new message, with its kind and its time."""
        self._key, self._show = key, show
        self._seen: OrderedDict[bytes, None] = OrderedDict()
        self._lock = threading.Lock()
        self._places = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.refused = 0
        super().__init__(address, _Connection)

    def process_request(self, request, client_address) -> None:  # type: ignore[no-untyped-def]
        if not self._places.acquire(blocking=False):  # a flood must not take all the memory
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except RuntimeError:  # no new thread could be started
            self._places.release()
            raise

    def process_request_thread(self, request, client_address) -> None:  # type: ignore[no-untyped-def]
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._places.release()

    def handle_error(self, request, client_address) -> None:  # type: ignore[no-untyped-def]
        with self._lock:
            self.refused += 1

    def take(self, message: bytes) -> bytes | None:
        """The answer to a real message, after it was shown; None: not made with our key."""
        found = open_message(self._key, message)
        with self._lock:
            if found is None:
                self.refused += 1
                return None
            if message not in self._seen:
                self._show(*found)
                self._seen[message] = None
                if len(self._seen) > SEEN_LIMIT:
                    self._seen.popitem(last=False)
        return answer_to(self._key, message)


class _Connection(socketserver.BaseRequestHandler):
    server: Receiver

    def handle(self) -> None:
        until = time.monotonic() + NETWORK_S
        answer = self.server.take(receive_exactly(self.request, MESSAGE_BYTES, until))
        if answer is not None:
            self.request.sendall(answer)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--host", default="127.0.0.1", help="the address to listen on")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--show-all", action="store_true", help="also show 'nothing'")
    args = parser.parse_args(argv)

    def show(kind: str, when: int) -> None:
        if kind != NOTHING or args.show_all:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(when))
            print(f"{kind.upper()}  {stamp}", flush=True)

    try:
        receiver = Receiver((args.host, args.port), load_key(args.key_file), show)
    except (AlarmError, OSError) as exc:
        print(f"alarm_receiver: {exc}", file=sys.stderr)
        return 2
    print("SIMULATED receiver. Waiting for messages. Ctrl+C ends it.", flush=True)
    with receiver:
        try:
            receiver.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
