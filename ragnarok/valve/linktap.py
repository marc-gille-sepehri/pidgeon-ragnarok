"""LinkTap cloud-API valve controller.

Built against the verified LinkTap cloud API:
  Base URL: https://www.link-tap.com/api
  POST /getAllDevices       -> gateways + taplinkers
  POST /activateInstantMode -> switch a valve on/off

Every request carries ``username`` (LinkTap e-mail) and ``apiKey``.
A success response contains ``{"result": "ok", ...}``; anything else is an error.

The cloud API rejects calls made less than 15 seconds apart, so this client keeps
a simple client-side guard (see ``rate_limit_seconds``).
"""

from __future__ import annotations

import time
from typing import Callable

import requests

from ragnarok.valve.base import ValveError

API_BASE_URL = "https://www.link-tap.com/api"
MIN_DURATION = 1
MAX_DURATION = 1439
DEFAULT_RATE_LIMIT_SECONDS = 15.0


class LinkTapValve:
    """:class:`~ragnarok.valve.base.ValveController` backed by the LinkTap cloud API."""

    def __init__(
        self,
        username: str,
        api_key: str,
        gateway_id: str,
        zones: dict[str, str],
        *,
        session: requests.Session | None = None,
        base_url: str = API_BASE_URL,
        rate_limit_seconds: float = DEFAULT_RATE_LIMIT_SECONDS,
        wait_on_rate_limit: bool = True,
        timeout: float = 10.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.username = username
        self.api_key = api_key
        self.gateway_id = gateway_id
        self.zones = dict(zones)
        self.base_url = base_url.rstrip("/")
        self.rate_limit_seconds = rate_limit_seconds
        self.wait_on_rate_limit = wait_on_rate_limit
        self.timeout = timeout
        self._session = session or requests.Session()
        self._clock = clock
        self._sleep = sleep
        self._last_call_at: float | None = None

    # -- ValveController interface ------------------------------------------

    def open(self, zone: str, minutes: int = 1, eco: bool = False) -> None:
        if not MIN_DURATION <= minutes <= MAX_DURATION:
            raise ValveError(
                f"minutes must be between {MIN_DURATION} and {MAX_DURATION}, got {minutes}"
            )
        taplinker_id = self._resolve(zone)
        self._activate_instant_mode(
            taplinker_id, action=True, duration=minutes, eco=eco
        )

    def close(self, zone: str) -> None:
        taplinker_id = self._resolve(zone)
        self._activate_instant_mode(taplinker_id, action=False, duration=0, eco=False)

    def list_zones(self) -> list[str]:
        return list(self.zones)

    # -- LinkTap-specific helpers -------------------------------------------

    def get_all_devices(self) -> dict:
        """POST /getAllDevices — returns gateways and their taplinkers.

        Used by the CLI ``list`` command to discover gateway/taplinker ids."""
        return self._post("getAllDevices", {})

    # -- internals ----------------------------------------------------------

    def _resolve(self, zone: str) -> str:
        try:
            return self.zones[zone]
        except KeyError:
            known = ", ".join(sorted(self.zones)) or "<none configured>"
            raise ValveError(f"unknown zone {zone!r}; known zones: {known}") from None

    def _activate_instant_mode(
        self, taplinker_id: str, *, action: bool, duration: int, eco: bool
    ) -> dict:
        payload: dict = {
            "gatewayId": self.gateway_id,
            "taplinkerId": taplinker_id,
            "action": action,
            "duration": duration,
        }
        if eco:
            payload["eco"] = True
        return self._post("activateInstantMode", payload)

    def _post(self, endpoint: str, payload: dict) -> dict:
        self._enforce_rate_limit()
        body = {"username": self.username, "apiKey": self.api_key, **payload}
        url = f"{self.base_url}/{endpoint}"
        try:
            response = self._session.post(url, json=body, timeout=self.timeout)
        except requests.RequestException as exc:
            raise ValveError(f"HTTP request to {endpoint} failed: {exc}") from exc
        finally:
            self._last_call_at = self._clock()

        if response.status_code != 200:
            raise ValveError(
                f"{endpoint} returned HTTP {response.status_code}: {response.text}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise ValveError(f"{endpoint} returned non-JSON body: {response.text}") from exc

        if data.get("result") != "ok":
            message = data.get("result") or data.get("message") or data
            raise ValveError(f"{endpoint} failed: {message}")
        return data

    def _enforce_rate_limit(self) -> None:
        if self._last_call_at is None or self.rate_limit_seconds <= 0:
            return
        elapsed = self._clock() - self._last_call_at
        remaining = self.rate_limit_seconds - elapsed
        if remaining <= 0:
            return
        if self.wait_on_rate_limit:
            self._sleep(remaining)
        else:
            raise ValveError(
                f"rate limit: must wait {remaining:.1f}s between LinkTap API calls"
            )
