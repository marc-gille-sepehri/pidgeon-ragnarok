"""In-memory mock camera for development and tests — no network."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ragnarok.camera.base import Detection

DEFAULT_AI_TYPES = ("people", "vehicle", "dog_cat")

# Static "no signal" frame shipped with the server, served for the video stream
# when running against the mock camera (dry-run / tests). Loaded lazily once.
_PLACEHOLDER_PATH = (
    Path(__file__).resolve().parent.parent / "server" / "static" / "nosignal.jpg"
)
_PLACEHOLDER: bytes | None = None


def _placeholder_frame() -> bytes | None:
    global _PLACEHOLDER
    if _PLACEHOLDER is None:
        try:
            _PLACEHOLDER = _PLACEHOLDER_PATH.read_bytes()
        except OSError:
            _PLACEHOLDER = b""
    return _PLACEHOLDER or None


@dataclass
class MockCamera:
    """:class:`~ragnarok.camera.base.MotionSource` returning scripted detections.

    ``script`` is replayed in order; once exhausted (or if empty) it returns a
    no-detection reading. ``polls`` counts how often :meth:`poll` was called.
    """

    script: list[Detection] = field(default_factory=list)
    ai_types: tuple[str, ...] = DEFAULT_AI_TYPES
    connected: bool = False
    closed: bool = False
    polls: int = 0

    async def connect(self) -> None:
        self.connected = True

    async def poll(self) -> Detection:
        idx = self.polls
        self.polls += 1
        if idx < len(self.script):
            return self.script[idx]
        return Detection(motion=False, ai={t: False for t in self.ai_types})

    async def snapshot(self) -> bytes | None:
        return _placeholder_frame()

    async def close(self) -> None:
        self.closed = True
