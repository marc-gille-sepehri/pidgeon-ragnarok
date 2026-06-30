"""Tests for LinkTapValve — the HTTP layer is faked, no real API is contacted."""

from __future__ import annotations

import json

import pytest

from ragnarok.valve.base import ValveError
from ragnarok.valve.linktap import LinkTapValve


class FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload)

    def json(self) -> dict:
        return self._payload


class FakeSession:
    """Records POSTs and returns queued responses (default: result ok)."""

    def __init__(self, responses: list[FakeResponse] | None = None) -> None:
        self.requests: list[tuple[str, dict]] = []
        self._responses = list(responses or [])

    def post(self, url, json=None, timeout=None):  # noqa: A002 - mirror requests API
        self.requests.append((url, json))
        if self._responses:
            return self._responses.pop(0)
        return FakeResponse({"result": "ok"})


ZONES = {"terrasse": "abc123_1", "garten": "abc123_2"}


def make_valve(session: FakeSession) -> LinkTapValve:
    return LinkTapValve(
        username="me@example.com",
        api_key="KEY",
        gateway_id="GW1",
        zones=ZONES,
        session=session,
        rate_limit_seconds=0,  # disable waiting in tests
    )


def test_open_sends_correct_endpoint_and_params():
    session = FakeSession()
    valve = make_valve(session)

    valve.open("terrasse", minutes=5)

    assert len(session.requests) == 1
    url, body = session.requests[0]
    assert url == "https://www.link-tap.com/api/activateInstantMode"
    assert body["username"] == "me@example.com"
    assert body["apiKey"] == "KEY"
    assert body["gatewayId"] == "GW1"
    assert body["taplinkerId"] == "abc123_1"  # resolved from zone name
    assert body["action"] is True
    assert body["duration"] == 5
    assert "eco" not in body  # eco omitted when false


def test_open_with_eco_sets_flag():
    session = FakeSession()
    valve = make_valve(session)

    valve.open("garten", minutes=2, eco=True)

    _, body = session.requests[0]
    assert body["taplinkerId"] == "abc123_2"
    assert body["eco"] is True


def test_close_sends_action_false_and_zero_duration():
    session = FakeSession()
    valve = make_valve(session)

    valve.close("terrasse")

    url, body = session.requests[0]
    assert url.endswith("/activateInstantMode")
    assert body["action"] is False
    assert body["duration"] == 0
    assert body["taplinkerId"] == "abc123_1"


def test_result_not_ok_raises():
    session = FakeSession([FakeResponse({"result": "error", "message": "bad key"})])
    valve = make_valve(session)

    with pytest.raises(ValveError) as exc:
        valve.open("terrasse")
    assert "error" in str(exc.value) or "bad key" in str(exc.value)


def test_http_error_status_raises():
    session = FakeSession([FakeResponse({"result": "ok"}, status_code=500)])
    valve = make_valve(session)

    with pytest.raises(ValveError) as exc:
        valve.open("terrasse")
    assert "500" in str(exc.value)


def test_unknown_zone_raises_without_http_call():
    session = FakeSession()
    valve = make_valve(session)

    with pytest.raises(ValveError) as exc:
        valve.open("balkon")
    assert "balkon" in str(exc.value)
    assert session.requests == []  # no network attempted


def test_invalid_minutes_raises():
    valve = make_valve(FakeSession())
    with pytest.raises(ValveError):
        valve.open("terrasse", minutes=0)
    with pytest.raises(ValveError):
        valve.open("terrasse", minutes=2000)


def test_list_zones_returns_config_names():
    valve = make_valve(FakeSession())
    assert valve.list_zones() == ["terrasse", "garten"]


def test_get_all_devices_hits_endpoint():
    session = FakeSession(
        [FakeResponse({"result": "ok", "devices": [{"gatewayId": "GW1"}]})]
    )
    valve = make_valve(session)

    data = valve.get_all_devices()

    url, body = session.requests[0]
    assert url.endswith("/getAllDevices")
    assert body == {"username": "me@example.com", "apiKey": "KEY"}
    assert data["devices"][0]["gatewayId"] == "GW1"


def test_rate_limit_blocks_when_not_waiting():
    # Deterministic fake clock: time does not advance between calls.
    now = [1000.0]
    session = FakeSession()
    valve = LinkTapValve(
        username="me@example.com",
        api_key="KEY",
        gateway_id="GW1",
        zones=ZONES,
        session=session,
        rate_limit_seconds=15,
        wait_on_rate_limit=False,
        clock=lambda: now[0],
    )

    valve.close("terrasse")  # first call ok
    with pytest.raises(ValveError) as exc:
        valve.close("terrasse")  # immediate second call -> blocked
    assert "rate limit" in str(exc.value).lower()


def test_rate_limit_waits_then_proceeds():
    now = [1000.0]
    slept: list[float] = []

    def fake_sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds  # advance the clock as if we waited

    session = FakeSession()
    valve = LinkTapValve(
        username="me@example.com",
        api_key="KEY",
        gateway_id="GW1",
        zones=ZONES,
        session=session,
        rate_limit_seconds=15,
        wait_on_rate_limit=True,
        clock=lambda: now[0],
        sleep=fake_sleep,
    )

    valve.close("terrasse")
    valve.close("terrasse")  # should sleep ~15s, then succeed

    assert len(session.requests) == 2
    assert slept and slept[0] == pytest.approx(15.0, abs=0.01)
