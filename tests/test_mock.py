"""Tests for MockValve — records open/close, runs fully offline."""

from __future__ import annotations

import pytest

from ragnarok.valve.base import ValveController, ValveError
from ragnarok.valve.mock import MockValve


def test_mock_satisfies_interface():
    valve = MockValve(zones=["terrasse"])
    assert isinstance(valve, ValveController)


def test_open_records_call():
    valve = MockValve(zones=["terrasse", "garten"])

    valve.open("terrasse", minutes=3, eco=True)

    assert len(valve.calls) == 1
    call = valve.calls[0]
    assert call.op == "open"
    assert call.zone == "terrasse"
    assert call.minutes == 3
    assert call.eco is True


def test_close_records_call():
    valve = MockValve(zones=["terrasse"])

    valve.open("terrasse")
    valve.close("terrasse")

    assert [c.op for c in valve.calls] == ["open", "close"]
    assert valve.calls[1].zone == "terrasse"


def test_list_zones():
    valve = MockValve(zones=["terrasse", "garten"])
    assert valve.list_zones() == ["terrasse", "garten"]


def test_unknown_zone_raises_when_zones_configured():
    valve = MockValve(zones=["terrasse"])
    with pytest.raises(ValveError):
        valve.open("balkon")


def test_empty_zones_accepts_any():
    valve = MockValve()  # no zones configured -> permissive
    valve.open("whatever")
    assert valve.calls[0].zone == "whatever"
