"""P7-T6: encrypted template store (Sprint 10).

Iris templates are **biometric data**. Each one is one sealed file (``core.sealed``,
A17: ChaCha20-Poly1305, authenticated) directly in the subject's folder:
``<data>/subjects/<code>/tpl-<time>-<n>-<random>.iktpl``. The seal binds the subject and
the file name (``context_for``), so a template copied or moved to another subject, or
renamed, does not open; a changed, truncated or forged file fails authentication. With
no key nothing is written (``DataDir`` refuses plaintext unless a test allows it, and
this store refuses a DataDir without a key). Deleting a subject (``delete-subject``,
A19) removes its templates with the folder.

The store keeps opaque, versioned records: ``code_format`` (e.g. ``iris-a24-v1``),
``payload`` bytes (the iris module turns an ``IrisCode`` into them), which eye it is, and a few
quality numbers. It never decides a match and never returns a list of scores.

Plain layout inside the seal: ``IKTPL1\\n`` + one JSON header line (``code_format``,
``payload_bytes``, ``quality``, ``eye``) + the payload. Every field is checked on load.
``eye`` is one letter for both eyes, so the size of the file says nothing (Sprint 18, A41);
a template from before has no such field.
"""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from iriskey.core.eyes import EYES, LEFT, NONE, RIGHT
from iriskey.core.sealed import SealedFormatError, SealedKeyError, reader_for, writer_for
from iriskey.sinks.datadir import DataDir, DataDirError

MAGIC = b"IKTPL1\n"
SUFFIX = ".iktpl"
TMP_SUFFIX = ".tmp"
KIND = "tpl"
MAX_PAYLOAD = 64 * 1024  # an A24 code is 3584 bytes (bits + mask, packed)
MAX_HEADER = 4096
MAX_TEMPLATES = 64  # per subject
FORMAT_RE = re.compile(r"[a-z0-9][a-z0-9.-]{0,31}")
QUALITY_KEYS = 16
EYE_LETTERS = {RIGHT: "R", LEFT: "L", NONE: "-"}


class TemplateError(ValueError):
    """A template is malformed, forged, moved, or cannot be stored."""


@dataclass(frozen=True)
class TemplateRecord:
    code_format: str
    payload: bytes
    quality: Mapping[str, float] = field(default_factory=dict)
    eye: str = field(default=NONE, repr=False)  # of the person; NONE: nobody noted it

    def __post_init__(self) -> None:
        if self.eye not in (*EYES, NONE):
            raise TemplateError("eye must be right, left or none")
        if not isinstance(self.code_format, str) or not FORMAT_RE.fullmatch(self.code_format):
            raise TemplateError("code_format must be a short lowercase name")
        if not isinstance(self.payload, bytes) or not 0 < len(self.payload) <= MAX_PAYLOAD:
            raise TemplateError(f"payload must be 1..{MAX_PAYLOAD} bytes")
        if not isinstance(self.quality, Mapping) or len(self.quality) > QUALITY_KEYS:
            raise TemplateError(f"quality must be a mapping of at most {QUALITY_KEYS} numbers")
        for k, v in self.quality.items():
            ok = isinstance(k, str) and re.fullmatch(r"[a-z_]{1,32}", k) is not None
            ok = ok and isinstance(v, int | float) and not isinstance(v, bool)
            if not ok or not math.isfinite(v):
                raise TemplateError("quality values must be finite numbers with short names")


class TemplateStore:
    """Templates of **one** subject (``DataDir.for_subject``)."""

    def __init__(self, subject_dir: DataDir) -> None:
        if not isinstance(subject_dir, DataDir) or not subject_dir.encrypted:
            raise TemplateError("templates need an encrypted subject DataDir (S7-T1)")
        if subject_dir.root.parent.name != "subjects":
            raise TemplateError("templates live only in a subject folder (A19)")
        self._dir = subject_dir
        self.subject = subject_dir.root.name

    def names(self) -> list[str]:
        out = []
        for entry in sorted(os.scandir(self._dir.root), key=lambda e: e.name):
            if entry.name.endswith(SUFFIX) and entry.is_file(follow_symlinks=False):
                out.append(entry.name[: -len(SUFFIX)])
        return out

    def save(self, record: TemplateRecord) -> str:
        """Seal and store one template; returns its name. The seal is bound to the
        final name, but the bytes are written to a hidden temporary file first and
        linked to the final name only when complete (never overwriting), then the
        folder is synced: a crash leaves at most a ``.tmp`` file (ignored, removed by
        the next save), never a torn template that would block the gallery."""
        if not isinstance(record, TemplateRecord):
            raise TemplateError("save() takes a TemplateRecord")
        self._remove_leftovers()
        if len(self.names()) >= MAX_TEMPLATES:
            raise TemplateError(f"at most {MAX_TEMPLATES} templates per subject")
        header = json.dumps(
            {
                "code_format": record.code_format,
                "payload_bytes": len(record.payload),
                "quality": dict(record.quality),
                "eye": EYE_LETTERS[record.eye],
            },
            sort_keys=True,
        ).encode()
        data = MAGIC + header + b"\n" + record.payload
        self._dir.require_free(len(data) + 4096)
        name = self._dir.new_name(KIND)
        final = self._dir.path(name, SUFFIX)
        tmp = final.with_name(f".{final.name}{TMP_SUFFIX}")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(tmp, flags, 0o600)
        try:
            raw = os.fdopen(fd, "wb", buffering=0)
            writer = writer_for(raw, self._dir.key, final)  # sealed for the final name
            try:
                writer.write(data)
            except BaseException:
                writer.abort()  # type: ignore[union-attr]
                raise
            writer.close()  # writes the final record and syncs the file
            os.link(tmp, final)  # fails if the name exists: never overwrites
        finally:
            tmp.unlink(missing_ok=True)
        _sync_dir(self._dir.root)
        return name

    def load(self, name: str) -> TemplateRecord:
        path = self._path(name)
        try:
            with path.open("rb") as raw:
                stream, size = reader_for(raw, self._dir.key, path)
                if size > len(MAGIC) + MAX_HEADER + 1 + MAX_PAYLOAD:
                    raise TemplateError("template file too large")
                data = stream.read()
        except (SealedFormatError, SealedKeyError, OSError) as exc:
            raise TemplateError(f"template {name} does not open: {type(exc).__name__}") from None
        return _parse(data)

    def load_all(self) -> list[tuple[str, TemplateRecord]]:
        """Every readable template; a damaged one raises (never silently skipped)."""
        return [(name, self.load(name)) for name in self.names()]

    def delete(self, name: str) -> None:
        self._path(name).unlink()
        _sync_dir(self._dir.root)

    def _remove_leftovers(self) -> None:
        """Temporary files of a save that crashed (never complete templates)."""
        for entry in os.scandir(self._dir.root):
            if entry.name.startswith(".") and entry.name.endswith(SUFFIX + TMP_SUFFIX):
                if entry.is_file(follow_symlinks=False):
                    Path(entry.path).unlink(missing_ok=True)

    def _path(self, name: str) -> Path:
        try:
            path = self._dir.path(name, SUFFIX)
        except DataDirError as exc:
            raise TemplateError(str(exc)) from None
        if path.is_symlink() or not path.is_file():
            raise TemplateError(f"no template {name}")
        return path


def _parse(data: bytes) -> TemplateRecord:
    if not data.startswith(MAGIC):
        raise TemplateError("not a template (magic)")
    rest = data[len(MAGIC) :]
    end = rest.find(b"\n", 0, MAX_HEADER + 1)
    if end < 0:
        raise TemplateError("template header missing or too long")
    try:
        header = json.loads(rest[:end].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise TemplateError("template header is not JSON") from None
    known = {"code_format", "payload_bytes", "quality"}
    if not isinstance(header, dict) or set(header) not in (known, known | {"eye"}):
        raise TemplateError("template header has wrong keys")
    letter = header.get("eye", EYE_LETTERS[NONE])
    eye = next((word for word, known_letter in EYE_LETTERS.items() if known_letter == letter), None)
    if eye is None:
        raise TemplateError("template eye is not known")
    payload = rest[end + 1 :]
    size = header["payload_bytes"]
    if isinstance(size, bool) or not isinstance(size, int) or size != len(payload):
        raise TemplateError("template payload length does not match")
    if not isinstance(header["quality"], dict):
        raise TemplateError("template quality must be a mapping")
    return TemplateRecord(header["code_format"], payload, header["quality"], eye)


def _sync_dir(path: Path) -> None:
    """fsync a folder so a new or removed name survives a power cut (POSIX only)."""
    if os.name != "posix":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
