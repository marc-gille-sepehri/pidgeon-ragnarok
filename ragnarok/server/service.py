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
        on_motion: Callable[[], None] | None = None,
    ) -> None:
        self.camera = camera
        self.hub = hub
        self.poll_s = poll_s
        self.reconnect_s = reconnect_s
        self.on_motion = on_motion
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
                    if det.any() and self.on_motion is not None:
                        self.on_motion()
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
    """Motion-reactive watering loop, start/stop-able, broadcasting valve events.

    The unit of action is a *sequence*: fire tap 1 for ``burst_s`` seconds, then
    tap 2 for ``burst_s`` seconds (each with a >=1-minute hardware safety auto-off).
    While running, a sequence is triggered by **either** detected motion **or** the
    ``interval_min``-minute timer, whichever comes first — so motion waters
    immediately, and an idle yard still gets a sequence every ``interval_min``.
    Detection is fed in via :meth:`notify_motion` (wired from :class:`CameraService`).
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
        self._motion = asyncio.Event()

    def notify_motion(self) -> None:
        """Signal that motion was detected; triggers a sequence on the next wait."""
        self._motion.set()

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
        """Ad-hoc one-shot: fire the both-tap sequence once, now.

        Ignored while the patrol loop or another burst is already running."""
        if self.running or self.bursting or not self.zones:
            return
        self.bursting = True
        self._burst_task = asyncio.create_task(self._run_burst())

    async def _run_burst(self) -> None:
        idle = asyncio.Event()  # never set -> the sequence runs to completion
        try:
            await self._sequence(idle, trigger="manual")
        finally:
            self.bursting = False
            self._burst_task = None

    async def _sequence(self, stop: asyncio.Event, *, trigger: str) -> None:
        """Fire every zone once for ``burst_s``, back-to-back.

        Zones fire sequentially because the LinkTap cloud API rejects calls made
        less than 15s apart, so two taps can't open at the same instant.
        ``trigger`` is one of "motion" / "scheduled" / "manual" / "start"."""
        safety_minutes = max(1, math.ceil(self.burst_s / 60))
        await self.hub.broadcast(
            {"type": "sequence", "state": "running", "trigger": trigger}
        )
        try:
            for zone in self.zones:
                if stop.is_set():
                    break
                await self._fire(zone, safety_minutes, stop)
        finally:
            await self.hub.broadcast(
                {"type": "sequence", "state": "done", "trigger": trigger}
            )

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
        period_s = self.interval_min * 60.0
        trigger = "start"
        try:
            while not self._stop.is_set():
                await self._sequence(self._stop, trigger=trigger)
                if self._stop.is_set():
                    break
                trigger = await self._wait_next(period_s)
                if trigger == "stop":
                    break
        finally:
            if self.active_zone is not None:
                await self._close(self.active_zone)
            self.running = False
            self._task = None
            await self.hub.broadcast({"type": "patrol", "state": "stopped"})

    async def _wait_next(self, period_s: float) -> str:
        """Wait until motion, the ``period_s`` timer, or stop — whichever is first.

        Returns the trigger for the next sequence: "motion", "scheduled", or "stop"."""
        self._motion.clear()
        stop_wait = asyncio.create_task(self._stop.wait())
        motion_wait = asyncio.create_task(self._motion.wait())
        try:
            done, pending = await asyncio.wait(
                {stop_wait, motion_wait},
                timeout=max(0.0, period_s),
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for task in (stop_wait, motion_wait):
                task.cancel()
        if self._stop.is_set():
            return "stop"
        if motion_wait in done:
            return "motion"
        return "scheduled"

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
