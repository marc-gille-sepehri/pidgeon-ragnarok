"""Async services driving the server: camera polling and the patrol (watering) loop.

Both run on the server's event loop and push events through the :class:`Hub`.
The valve controller is synchronous (blocking ``requests``), so its calls are
off-loaded with ``asyncio.to_thread`` to keep the loop responsive.
"""

from __future__ import annotations

import asyncio
import math
from typing import Awaitable, Callable

from ragnarok.camera.base import CameraError, MotionSource
from ragnarok.server.hub import Hub
from ragnarok.valve.base import ValveController, ValveError

Sleeper = Callable[[float], Awaitable[None]]


async def _interruptible_sleep(stop: asyncio.Event, seconds: float) -> None:
    """Sleep up to ``seconds``, returning early if ``stop`` is set.

    Always yields to the event loop at least once, even for a zero/negative delay,
    so a tight poll loop can never starve the loop (and miss a stop request)."""
    if seconds <= 0:
        await asyncio.sleep(0)
        return
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        pass


class CameraService:
    """Continuously polls the camera and broadcasts motion/AI detections.

    Runs for the whole server lifetime (independent of patrol). Reconnects with a
    backoff if the camera errors out. Also exposes the latest snapshot for video.
    """

    def __init__(
        self,
        camera: MotionSource,
        hub: Hub,
        *,
        poll_s: float = 2.0,
        reconnect_s: float = 10.0,
    ) -> None:
        self.camera = camera
        self.hub = hub
        self.poll_s = poll_s
        self.reconnect_s = reconnect_s
        self.connected = False
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)
        try:
            await self.camera.close()
        except Exception:
            pass

    async def snapshot(self) -> bytes | None:
        try:
            return await self.camera.snapshot()
        except CameraError:
            return None

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.camera.connect()
                self.connected = True
                await self.hub.broadcast({"type": "camera", "state": "connected"})
                while not self._stop.is_set():
                    det = await self.camera.poll()
                    await self.hub.broadcast(
                        {
                            "type": "motion",
                            "motion": det.motion,
                            "ai": det.ai,
                            "any": det.any(),
                        }
                    )
                    await _interruptible_sleep(self._stop, self.poll_s)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # CameraError or unexpected
                self.connected = False
                await self.hub.broadcast(
                    {"type": "camera", "state": "error", "detail": str(exc)}
                )
                await _interruptible_sleep(self._stop, self.reconnect_s)


class PatrolService:
    """The alternating watering loop, start/stop-able, broadcasting valve events.

    Each cycle opens a zone for ``burst_s`` seconds (with a >=1-minute hardware
    safety auto-off), closes it, then waits so activations start ``interval_min``
    minutes apart. Motion/camera handling lives in :class:`CameraService`.
    """

    def __init__(
        self,
        controller: ValveController,
        hub: Hub,
        *,
        interval_min: float = 5.0,
        burst_s: float = 20.0,
    ) -> None:
        self.controller = controller
        self.hub = hub
        self.interval_min = interval_min
        self.burst_s = burst_s
        self.zones = controller.list_zones()
        self.running = False
        self.bursting = False
        self.active_zone: str | None = None
        self._task: asyncio.Task | None = None
        self._burst_task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    def state(self) -> dict:
        return {
            "running": self.running,
            "bursting": self.bursting,
            "zones": self.zones,
            "active_zone": self.active_zone,
            "interval_min": self.interval_min,
            "burst_s": self.burst_s,
        }

    async def start(self) -> None:
        if self.running or self.bursting or not self.zones:
            return
        self._stop = asyncio.Event()
        self.running = True
        self._task = asyncio.create_task(self._run())
        await self.hub.broadcast({"type": "patrol", "state": "running"})

    async def burst_all(self) -> None:
        """Ad-hoc one-shot: fire every zone once for ``burst_s``, back-to-back.

        Ignored while the patrol loop or another burst is already running. Zones
        are fired sequentially because the LinkTap cloud API rejects calls made
        less than 15s apart, so two taps can't open at the same instant."""
        if self.running or self.bursting or not self.zones:
            return
        self.bursting = True
        self._burst_task = asyncio.create_task(self._run_burst())

    async def _run_burst(self) -> None:
        safety_minutes = max(1, math.ceil(self.burst_s / 60))
        idle = asyncio.Event()  # never set -> bursts run their full duration
        await self.hub.broadcast({"type": "burst", "state": "running"})
        try:
            for zone in self.zones:
                await self._fire(zone, safety_minutes, idle)
        finally:
            self.bursting = False
            self._burst_task = None
            await self.hub.broadcast({"type": "burst", "state": "done"})

    async def stop(self) -> None:
        if self._burst_task is not None:
            self._burst_task.cancel()
            await asyncio.gather(self._burst_task, return_exceptions=True)
            if self.active_zone is not None:
                await self._close(self.active_zone)
            self.bursting = False
        if not self.running:
            return
        self._stop.set()
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)

    async def _run(self) -> None:
        safety_minutes = max(1, math.ceil(self.burst_s / 60))
        period_s = self.interval_min * 60.0
        idx = 0
        try:
            while not self._stop.is_set():
                zone = self.zones[idx % len(self.zones)]
                await self._fire(zone, safety_minutes, self._stop)
                idx += 1
                await _interruptible_sleep(self._stop, period_s - self.burst_s)
        finally:
            if self.active_zone is not None:
                await self._close(self.active_zone)
            self.running = False
            self._task = None
            await self.hub.broadcast({"type": "patrol", "state": "stopped"})

    async def _fire(self, zone: str, safety_minutes: int, stop: asyncio.Event) -> None:
        try:
            await asyncio.to_thread(self.controller.open, zone, safety_minutes)
        except ValveError as exc:
            await self.hub.broadcast(
                {"type": "error", "detail": f"open {zone}: {exc}"}
            )
            return
        self.active_zone = zone
        await self.hub.broadcast(
            {
                "type": "valve",
                "zone": zone,
                "state": "open",
                "minutes": safety_minutes,
                "burst_s": self.burst_s,
            }
        )
        await _interruptible_sleep(stop, self.burst_s)
        await self._close(zone)

    async def _close(self, zone: str) -> None:
        try:
            await asyncio.to_thread(self.controller.close, zone)
        except ValveError as exc:
            await self.hub.broadcast(
                {"type": "error", "detail": f"close {zone}: {exc}"}
            )
        finally:
            self.active_zone = None
            await self.hub.broadcast(
                {"type": "valve", "zone": zone, "state": "closed"}
            )
