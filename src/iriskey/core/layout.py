"""Names of the data layout, in one place (architecture review, Sprint 7).

``core.recording`` (recording files), ``sinks.datadir`` (subject folders) and
``core.sealed.context_for`` (which binds a file's place into its seal) all use these.
Changing one changes the seal of every new file; old sealed files then no longer read.
"""

from __future__ import annotations

SUBJECTS_DIR = "subjects"
FRAMES_FILE = "frames.y"
INDEX_FILE = "frames.jsonl"
PARTIAL_SUFFIX = ".partial"
RECORDING_FILES = frozenset({FRAMES_FILE, INDEX_FILE})
