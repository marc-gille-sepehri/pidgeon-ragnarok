"""In-memory mock valve controller for development and tests.

Performs no I/O — it only records the calls it receives so they can be inspected
(or printed via ``--dry-run``)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from ragnarok.valve.base import ValveError

logger = logging.getLogger("ragnarok.mock")


@dataclass
class Call:
    op: str  # "open" | "close"
    zone: str
    minutes: int = 0
    eco: bool = False


@dataclass
class MockValve:
    """:class:`~ragnarok.valve.base.ValveController` that just logs/records calls."""

    zones: list[str] = field(default_factory=list)
    calls: list[Call] = field(default_factory=list)

    def open(self, zone: str, minutes: int = 1, eco: bool = False) -> None:
        self._check_zone(zone)
        self.calls.append(Call("open", zone, minutes=minutes, eco=eco))
        logger.info("OPEN zone=%s minutes=%s eco=%s", zone, minutes, eco)

    def close(self, zone: str) -> None:
        self._check_zone(zone)
        self.calls.append(Call("close", zone))
        logger.info("CLOSE zone=%s", zone)

    def list_zones(self) -> list[str]:
        return list(self.zones)

    def _check_zone(self, zone: str) -> None:
        # Only validate when zones are configured; an empty list means "accept any".
        if self.zones and zone not in self.zones:
            known = ", ".join(sorted(self.zones))
            raise ValveError(f"unknown zone {zone!r}; known zones: {known}")
