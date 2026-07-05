"""Server tests — drive the FastAPI app with mock valve + camera, fully offline."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from ragnarok.camera.base import Detection
from ragnarok.camera.mock import MockCamera
from ragnarok.server import create_app
from ragnarok.valve.mock import MockValve


class AlwaysMotion:
    """Camera that reports motion on every poll (script timing is racy because the
    service starts polling before the test client connects)."""

    def __init__(self, ai=None):
        self._det = Detection(motion=True, ai=ai or {"people": True, "dog_cat": False})
        self.connected = self.closed = False

    async def connect(self):
        self.connected = True

    async def poll(self):
        return self._det

    async def snapshot(self):
        return b"\xff\xd8jpegbytes\xff\xd9"

    async def close(self):
        self.closed = True


def make_client(camera=None) -> TestClient:
    valve = MockValve(zones=["rotating_sprinkler", "panning_sprinkler"])
    camera = camera or MockCamera(script=[Detection(motion=True, ai={"people": True})])
    app = create_app(
        valve,
        camera,
        interval_min=0.002,  # ~0.12s between activations (fast, non-zero)
        burst_s=0.01,        # near-instant bursts (mock does no I/O)
        motion_poll_s=0.01,  # poll quickly without hot-spinning
        video_fps=20.0,
    )
    return TestClient(app)


def _drain_until(ws, wanted_type, max_msgs=50):
    for _ in range(max_msgs):
        msg = ws.receive_json()
        if msg.get("type") == wanted_type:
            return msg
    raise AssertionError(f"never saw a {wanted_type!r} message")


def test_index_and_state():
    with make_client() as client:
        r = client.get("/")
        assert r.status_code == 200 and "RAGNARÖK" in r.text
        s = client.get("/api/state").json()
        assert s["running"] is False
        assert s["zones"] == ["rotating_sprinkler", "panning_sprinkler"]


def test_ws_hello_then_start_emits_valve_events():
    with make_client() as client:
        with client.websocket_connect("/ws") as ws:
            hello = ws.receive_json()
            assert hello["type"] == "hello"
            assert hello["running"] is False
            assert hello["zones"][0] == "rotating_sprinkler"

            ws.send_json({"cmd": "start"})
            # patrol should report running and then push valve open/close events
            patrol = _drain_until(ws, "patrol")
            assert patrol["state"] == "running"
            valve = _drain_until(ws, "valve")
            assert valve["zone"] == "rotating_sprinkler"
            assert valve["state"] in ("open", "closed")

            ws.send_json({"cmd": "stop"})
            # eventually a patrol stopped event arrives
            for _ in range(100):
                msg = ws.receive_json()
                if msg.get("type") == "patrol" and msg["state"] == "stopped":
                    break
            else:
                raise AssertionError("patrol never stopped")


def test_ws_pushes_motion_detection():
    with make_client(camera=AlwaysMotion()) as client:
        with client.websocket_connect("/ws") as ws:
            assert ws.receive_json()["type"] == "hello"
            motion = _drain_until(ws, "motion")
            assert motion["motion"] is True
            assert motion["any"] is True
            assert motion["ai"]["people"] is True


def test_ws_burst_fires_all_zones_once():
    with make_client() as client:
        with client.websocket_connect("/ws") as ws:
            assert ws.receive_json()["type"] == "hello"
            ws.send_json({"cmd": "burst"})

            seq = _drain_until(ws, "sequence")
            assert seq["state"] == "running" and seq["trigger"] == "manual"
            # both zones should each open then close, in order
            opens = []
            for _ in range(200):
                m = ws.receive_json()
                if m.get("type") == "valve" and m["state"] == "open":
                    opens.append(m["zone"])
                if m.get("type") == "sequence" and m["state"] == "done":
                    break
            assert opens == ["rotating_sprinkler", "panning_sprinkler"]


def test_motion_triggers_sequence_during_patrol():
    from ragnarok.server.service import PatrolService
    from ragnarok.server.hub import Hub
    import asyncio

    async def go():
        valve = MockValve(zones=["a", "b"])
        # long idle interval: only motion should trigger the next sequence quickly
        svc = PatrolService(valve, Hub(), interval_min=999.0, burst_s=0.01)
        await svc.start()
        await asyncio.sleep(0.05)          # let the initial "start" sequence run
        n_before = len(valve.calls)
        svc.notify_motion()                # simulate a detection
        await asyncio.sleep(0.1)           # sequence should fire promptly
        n_after = len(valve.calls)
        await svc.stop()
        return n_before, n_after

    before, after = asyncio.run(go())
    # a full both-tap sequence = 4 valve ops (open/close x2) beyond the first
    assert after - before >= 4


def test_burst_ignored_while_patrol_running():
    from ragnarok.server.service import PatrolService
    from ragnarok.server.hub import Hub
    import asyncio

    async def go():
        valve = MockValve(zones=["a", "b"])
        svc = PatrolService(valve, Hub(), interval_min=0.001, burst_s=0.001)
        await svc.start()
        await svc.burst_all()      # must be a no-op while patrol runs
        assert svc.bursting is False
        await svc.stop()
        return True

    assert asyncio.run(go())


def test_rest_start_stop_patrol():
    with make_client() as client:
        started = client.post("/api/patrol/start").json()
        assert started["running"] is True
        time.sleep(0.05)
        stopped = client.post("/api/patrol/stop").json()
        assert stopped["running"] is False


def test_video_route_registered():
    # The MJPEG response is an infinite multipart stream — great for a browser
    # <img>, but Starlette's TestClient can't tear down an endless body, so we
    # assert the route exists rather than draining it. Frame production is covered
    # by test_mock_camera_snapshot_serves_placeholder below.
    with make_client() as client:
        paths = {r.path for r in client.app.routes}
        assert "/video" in paths


def test_mock_camera_snapshot_serves_placeholder():
    # The real MockCamera returns the shipped nosignal.jpg for the video pane.
    import asyncio

    frame = asyncio.run(MockCamera().snapshot())
    assert frame is not None and frame[:2] == b"\xff\xd8"  # JPEG magic
