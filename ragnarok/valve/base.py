"""Provider-agnostic valve-control interface.

The later Ragnarök pipeline depends only on :class:`ValveController` — never on
LinkTap directly. A second implementation (e.g. the gateway's local HTTP API) can
be added behind this same interface without touching callers.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


class ValveError(Exception):
    """Raised when a valve operation fails (unknown zone, HTTP error,
    API result != "ok", rate-limit violation, ...)."""


@runtime_checkable
class ValveController(Protocol):
    """Minimal, provider-agnostic valve interface.

    ``zone`` is always a speaking name (e.g. ``"terrasse"``), resolved to the
    real hardware id via configuration. Callers never deal with raw ids.
    """

    def open(self, zone: str, minutes: int = 1, eco: bool = False) -> None:
        """Open the valve of ``zone`` for ``minutes`` minutes (1..1439)."""
        ...

    def close(self, zone: str) -> None:
        """Close the valve of ``zone``."""
        ...

    def list_zones(self) -> list[str]:
        """Return the configured zone names."""
        ...
