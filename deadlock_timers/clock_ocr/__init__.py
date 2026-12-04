"""Automatic match clock: HUD capture -> (digit templates | Windows OCR) -> fusion.

Pure pieces (parse, fusion) import anywhere, even without pillow/numpy (WSL
tests). OcrClock is loaded lazily because it pulls in pillow/numpy.
"""
from .fusion import ClockFusion, FUSION_POLICY
from .parse import parse_clock_text

__all__ = ["OcrClock", "ClockFusion", "FUSION_POLICY", "parse_clock_text"]


def __getattr__(name):
    if name == "OcrClock":
        from .source import OcrClock
        return OcrClock
    raise AttributeError(name)
