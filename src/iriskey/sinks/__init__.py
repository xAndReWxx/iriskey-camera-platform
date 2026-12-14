"""Sinks: consumers of frames and camera capabilities (recorder, video, stills).

Sinks use the FrameBus and the CaptureManager; they never touch a camera source directly
(A11) and write biometric data only through ``DataDir`` (inside the data root).
"""
