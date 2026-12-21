"""Preview stream authentication (S7-T2): challenge-response with a shared token.

Protocol (one line each way, then the MPEG-TS stream)::

    server -> client   IRISKEY-PREVIEW/1 <nonce: 32 hex>\\n
    client -> server   <HMAC-SHA256(token, "iriskey preview v1\\0" + nonce): 64 hex>\\n
    server -> client   OK\\n                  then the video; on any failure: close

The token (32 random bytes, ``preview.token`` in ``keys_dir``, created by
``python -m iriskey init-keys``; copy it to the viewer's machine over SSH) never crosses
the network, and every connection gets a new nonce, so a recorded answer is useless.
The server waits at most ``auth_timeout`` seconds for the answer; a wrong answer is
refused after a short delay. **This is authentication, not encryption:** on a LAN the
video itself is still plain MPEG-TS. Keep using the SSH tunnel (loopback default),
which also encrypts; ``allow_lan`` is for a trusted network only.

Plain VLC cannot answer the challenge: view through ``scripts/preview_proxy.py`` on the
viewer's machine (it logs in and serves VLC on its own loopback port).
"""

from __future__ import annotations

import hashlib
import hmac
import socket
import time

PROTOCOL = b"IRISKEY-PREVIEW/1"
CHALLENGE_PREFIX = PROTOCOL + b" "
NONCE_BYTES = 16
MIN_TOKEN_BYTES = 16
OK_LINE = b"OK\n"
MAX_LINE = 128  # bytes; both lines are far shorter
_CONTEXT = b"iriskey preview v1\0"


class PreviewAuthError(ConnectionError):
    """The handshake failed (wrong token, junk, timeout or a closed connection)."""


def check_token(token: object) -> bytes:
    if not isinstance(token, bytes) or len(token) < MIN_TOKEN_BYTES:
        raise ValueError(f"the preview needs a token of at least {MIN_TOKEN_BYTES} bytes")
    return token


def challenge_line(nonce: bytes) -> bytes:
    return CHALLENGE_PREFIX + nonce.hex().encode("ascii") + b"\n"


def _mac(token: bytes, nonce: bytes) -> bytes:
    return hmac.new(token, _CONTEXT + nonce, hashlib.sha256).hexdigest().encode("ascii")


def response_line(token: bytes, nonce: bytes) -> bytes:
    return _mac(token, nonce) + b"\n"


def verify(token: bytes, nonce: bytes, line: bytes) -> bool:
    """Constant-time check of the client's answer line (newline included)."""
    return hmac.compare_digest(line, response_line(token, nonce))


def read_line(sock: socket.socket, deadline: float) -> bytes:
    """One ``\\n``-terminated line of at most MAX_LINE bytes before ``deadline``
    (``time.monotonic``); raises PreviewAuthError otherwise. Reads byte by byte, so
    nothing after the line is consumed."""
    line = bytearray()
    while not line.endswith(b"\n"):
        left = deadline - time.monotonic()
        if left <= 0:
            raise PreviewAuthError("handshake timed out")
        sock.settimeout(left)
        try:
            part = sock.recv(1)
        except (TimeoutError, OSError) as exc:
            raise PreviewAuthError(f"handshake failed: {type(exc).__name__}") from None
        if not part:
            raise PreviewAuthError("connection closed during the handshake")
        line += part
        if len(line) > MAX_LINE:
            raise PreviewAuthError("handshake line too long")
    return bytes(line)


def client_handshake(sock: socket.socket, token: bytes, timeout: float = 5.0) -> None:
    """Viewer side: answer the challenge and wait for ``OK``. The socket keeps its
    timeout settings changed (set your own afterwards)."""
    check_token(token)
    deadline = time.monotonic() + timeout
    line = read_line(sock, deadline)
    if not line.startswith(CHALLENGE_PREFIX):
        raise PreviewAuthError("not an IrisKey preview (unknown greeting)")
    try:
        nonce = bytes.fromhex(line[len(CHALLENGE_PREFIX) :].strip().decode("ascii"))
    except (UnicodeDecodeError, ValueError):
        raise PreviewAuthError("bad challenge") from None
    if len(nonce) != NONCE_BYTES:
        raise PreviewAuthError("bad challenge")
    sock.sendall(response_line(token, nonce))
    if read_line(sock, deadline) != OK_LINE:
        raise PreviewAuthError("the preview refused the token")
