"""Tests for the alternating sequence loop — uses MockValve and a fake clock."""

from __future__ import annotations

import pytest

from ragnarok.cli import run_sequence
from ragnarok.valve.mock import MockValve


def test_alternates_zones_open_close_pairs():
    valve = MockValve(zones=["rotating_sprinkler", "panning_sprinkler"])
    slept: list[float] = []

    run_sequence(
        valve,
        valve.list_zones(),
        period_s=300.0,
        burst_s=20.0,
        cycles=4,
        sleep=slept.append,
    )

    ops = [(c.op, c.zone) for c in valve.calls]
    assert ops == [
        ("open", "rotating_sprinkler"),
        ("close", "rotating_sprinkler"),
        ("open", "panning_sprinkler"),
        ("close", "panning_sprinkler"),
        ("open", "rotating_sprinkler"),
        ("close", "rotating_sprinkler"),
        ("open", "panning_sprinkler"),
        ("close", "panning_sprinkler"),
    ]


def test_burst_uses_minimum_one_minute_safety_duration():
    valve = MockValve(zones=["rotating_sprinkler"])
    run_sequence(valve, valve.list_zones(), period_s=300.0, burst_s=20.0, cycles=1,
                 sleep=lambda s: None)
    # 20s burst -> opens with the 1-minute hardware safety auto-off
    assert valve.calls[0].op == "open"
    assert valve.calls[0].minutes == 1


def test_sleep_timing_burst_then_remainder_of_period():
    valve = MockValve(zones=["a", "b"])
    slept: list[float] = []
    run_sequence(valve, valve.list_zones(), period_s=300.0, burst_s=20.0, cycles=2,
                 sleep=slept.append)
    # per activation: sleep(burst) then sleep(period - burst); last cycle skips the gap
    assert slept == [20.0, 280.0, 20.0]


def test_closes_active_valve_on_interrupt():
    valve = MockValve(zones=["rotating_sprinkler", "panning_sprinkler"])

    def boom(_seconds: float) -> None:
        # interrupt during the very first burst, while a valve is open
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_sequence(valve, valve.list_zones(), period_s=300.0, burst_s=20.0,
                     sleep=boom)

    ops = [(c.op, c.zone) for c in valve.calls]
    # opened then closed in the finally despite the interrupt — no valve left open
    assert ops == [
        ("open", "rotating_sprinkler"),
        ("close", "rotating_sprinkler"),
    ]
