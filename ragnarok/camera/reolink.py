"""Reolink camera backed by ``reolink_aio`` (local LAN HTTP, async).

Wraps the snippet pattern:

    cam = Host(host, user, pass)
    await cam.get_host_data()      # cache capabilities/model
    await cam.get_states()         # refresh current states
    cam.motion_detected(channel)
    cam.ai_detected(channel, type)

``reolink_aio`` is imported lazily inside :meth:`connect` so the rest of the
package (and the offline tests) don't need the dependency installed.
"""

from __future__ import annotations

from ragnarok.camera.base import CameraError, Detection

DEFAULT_AI_TYPES = ("people", "vehicle", "dog_cat")


class ReolinkCamera:
    """:class:`~ragnarok.camera.base.MotionSource` for a Reolink camera/NVR."""

    def __init__(
        self,
        host: str,
        username: str,
        password: str,
        *,
        channel: int = 0,
        ai_types: tuple[str, ...] = DEFAULT_AI_TYPES,
    ) -> None:
        self.host = host
        self.username = username
        self.password = password
        self.channel = channel
        self.ai_types = tuple(ai_types)
        self._cam = None  # reolink_aio.api.Host, created on connect()

    async def connect(self) -> None:
        try:
            from reolink_aio.api import Host
        except ImportError as exc:  # pragma: no cover - import guard
            raise CameraError(
                "reolink_aio is not installed — run `pip install reolink-aio`"
            ) from exc
        self._cam = Host(self.host, self.username, self.password)
        try:
            await self._cam.get_host_data()
        except Exception as exc:  # reolink_aio raises a variety of errors
            raise CameraError(f"could not connect to camera {self.host}: {exc}") from exc

    async def poll(self) -> Detection:
        if self._cam is None:
            raise CameraError("camera not connected — call connect() first")
        try:
            await self._cam.get_states()
            motion = bool(self._cam.motion_detected(self.channel))
            ai = {
                t: bool(self._cam.ai_detected(self.channel, t)) for t in self.ai_types
            }
        except Exception as exc:
            raise CameraError(f"camera poll failed: {exc}") from exc
        return Detection(motion=motion, ai=ai)

    async def snapshot(self) -> bytes | None:
        if self._cam is None:
            raise CameraError("camera not connected — call connect() first")
        try:
            return await self._cam.get_snapshot(self.channel)
        except Exception as exc:
            raise CameraError(f"snapshot failed: {exc}") from exc

    async def close(self) -> None:
        if self._cam is not None:
            try:
                await self._cam.logout()
            finally:
                self._cam = None
