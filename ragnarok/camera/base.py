"""Provider-agnostic motion/AI detection interface.

Mirrors the valve design: the pipeline depends on :class:`MotionSource`, not on
Reolink. A second camera backend (or the mock) can drop in behind this interface.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@dataclass
class Detection:
    """One poll's worth of state for a single channel."""

    motion: bool = False
    ai: dict[str, bool] = field(default_factory=dict)

    def any(self) -> bool:
        """True if motion or any AI type is currently detected."""
        return self.motion or any(self.ai.values())


class CameraError(Exception):
    """Raised when a camera operation fails (connect / poll)."""


@runtime_checkable
class MotionSource(Protocol):
    """Async source of motion / AI detections."""

    async def connect(self) -> None:
        """Establish the connection and cache device capabilities."""
        ...

    async def poll(self) -> Detection:
        """Fetch current state and return a :class:`Detection`."""
        ...

    async def snapshot(self) -> bytes | None:
        """Return a current JPEG frame, or None if unavailable."""
        ...

    async def close(self) -> None:
        """Release the connection."""
        ...
