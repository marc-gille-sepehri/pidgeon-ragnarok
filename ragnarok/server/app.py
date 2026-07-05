"""FastAPI app: serves the phone UI, an MJPEG video stream, and a WebSocket that
pushes valve/motion/patrol events and accepts start/stop commands."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from ragnarok.camera.base import MotionSource
from ragnarok.server.hub import Hub
from ragnarok.server.service import CameraService, PatrolService
from ragnarok.valve.base import ValveController

STATIC_DIR = Path(__file__).resolve().parent / "static"
_BOUNDARY = "frame"


def create_app(
    controller: ValveController,
    camera: MotionSource,
    *,
    interval_min: float = 5.0,
    burst_s: float = 20.0,
    motion_poll_s: float = 2.0,
    video_fps: float = 2.0,
) -> FastAPI:
    hub = Hub()
    patrol = PatrolService(
        controller, hub, interval_min=interval_min, burst_s=burst_s
    )
    # Detected motion triggers a watering sequence (only acts while patrol runs).
    cam_svc = CameraService(
        camera, hub, poll_s=motion_poll_s, on_motion=patrol.notify_motion
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await cam_svc.start()
        try:
            yield
        finally:
            await patrol.stop()
            await cam_svc.stop()

    app = FastAPI(title="Ragnarök", lifespan=lifespan)
    app.state.hub = hub
    app.state.patrol = patrol
    app.state.camera_service = cam_svc

    @app.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return (STATIC_DIR / "index.html").read_text()

    @app.get("/api/state")
    async def state() -> dict:
        return {**patrol.state(), "camera_connected": cam_svc.connected}

    @app.post("/api/patrol/start")
    async def start_patrol() -> dict:
        await patrol.start()
        return patrol.state()

    @app.post("/api/patrol/stop")
    async def stop_patrol() -> dict:
        await patrol.stop()
        return patrol.state()

    @app.post("/api/burst")
    async def burst() -> dict:
        await patrol.burst_all()
        return patrol.state()

    @app.get("/video")
    async def video(request: Request) -> StreamingResponse:
        async def frames():
            delay = 1.0 / video_fps if video_fps > 0 else 0.5
            while not await request.is_disconnected():
                frame = await cam_svc.snapshot()
                if frame:
                    yield (
                        f"--{_BOUNDARY}\r\n"
                        "Content-Type: image/jpeg\r\n"
                        f"Content-Length: {len(frame)}\r\n\r\n"
                    ).encode() + frame + b"\r\n"
                await asyncio.sleep(delay)

        return StreamingResponse(
            frames(),
            media_type=f"multipart/x-mixed-replace; boundary={_BOUNDARY}",
        )

    @app.websocket("/ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()
        await hub.add(socket)
        # Send the current snapshot of state so a fresh client renders correctly.
        await socket.send_json(
            {
                "type": "hello",
                **patrol.state(),
                "camera_connected": cam_svc.connected,
            }
        )
        try:
            while True:
                msg = await socket.receive_json()
                cmd = msg.get("cmd")
                if cmd == "start":
                    await patrol.start()
                elif cmd == "stop":
                    await patrol.stop()
                elif cmd == "burst":
                    await patrol.burst_all()
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            await hub.remove(socket)

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    return app
