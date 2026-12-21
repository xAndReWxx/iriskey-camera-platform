"""Shared vision stage libraries (Sprint 9, A25): plain classes and functions that
modules compose. A library imports only ``core`` (and numpy/OpenCV); it is never a
``VisionModule`` and never drives hardware. ``vision.iris``: segment → normalise →
encode → match. The pupil stages (now in ``modules.eye``) move here when the Sprint 12
verify module needs them, so modules never import each other.
"""
