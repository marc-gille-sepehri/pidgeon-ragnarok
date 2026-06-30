"""Tests for concurrent patrol (sequence + camera polling) — fully offline."""

from __future__ import annotations

import asyncio

import pytest

from ragnarok.camera.base import Detection, MotionSource
from ragnarok.camera.mock import MockCamera
from ragnarok.cli import run_patrol
from ragnarok.valve.mock import MockValve


def test_mock_camera_satisfies_interface_and_scripts():
    cam = MockCamera(script=[Detection(motion=True, ai={"people": True})])

    async def go():
        await cam.connect()
        first = await cam.poll()
        second = await cam.poll()  # past the script -> no-detection
        await cam.close()
        return first, second

    first, second = asyncio.run(go())
    assert isinstance(cam, MotionSource)
    assert first.motion is True and first.any() is True
    assert second.motion is False and second.any() is False
    assert cam.connected and cam.closed and cam.polls == 2


def test_patrol_runs_sequence_and_polls_camera_concurrently():
    valve = MockValve(zones=["rotating_sprinkler", "panning_sprinkler"])
    cam = MockCamera(script=[Detection(motion=True, ai={"people": False})])
    seen: list[Detection] = []

    fired = asyncio.run(
        run_patrol(
            valve,
            valve.list_zones(),
            cam,
            period_s=0.0,      # no gap between activations
            burst_s=0.0,       # instantaneous bursts (mock does no real I/O)
            cycles=4,          # finite -> patrol ends when the sequence ends
            cam_interval_s=0.0,
            on_detection=seen.append,
        )
    )

    # sequence alternated and completed all 4 activations
    assert fired == 4
    ops = [(c.op, c.zone) for c in valve.calls]
    assert ops == [
        ("open", "rotating_sprinkler"), ("close", "rotating_sprinkler"),
        ("open", "panning_sprinkler"), ("close", "panning_sprinkler"),
        ("open", "rotating_sprinkler"), ("close", "rotating_sprinkler"),
        ("open", "panning_sprinkler"), ("close", "panning_sprinkler"),
    ]
    # camera connected, was polled at least once, and was cleaned up afterwards
    assert cam.connected and cam.polls >= 1 and cam.closed
    assert len(seen) >= 1
    assert seen[0].motion is True


def test_patrol_surfaces_camera_errors():
    valve = MockValve(zones=["a"])

    class BoomCamera:
        connected = closed = False

        async def connect(self):
            self.connected = True

        async def poll(self):
            raise RuntimeError("camera offline")

        async def close(self):
            self.closed = True

    cam = BoomCamera()
    # cycles=0 (infinite sequence) so the camera failure is what ends the run
    with pytest.raises(RuntimeError, match="camera offline"):
        asyncio.run(
            run_patrol(
                valve,
                valve.list_zones(),
                cam,
                period_s=10.0,
                burst_s=10.0,
                cycles=0,
                cam_interval_s=0.0,
            )
        )
    assert cam.closed  # camera cleaned up even on failure
