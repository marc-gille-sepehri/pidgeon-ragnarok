"""Typer CLI for the Ragnarök valve controller.

    ragnarok list                  show gateways + taplinkers (ids / names / status)
    ragnarok on <zone> [opts]      open the zone's valve
    ragnarok off <zone>            close the zone's valve
    ragnarok status                show configured zones
    ragnarok sequence [opts]       alternate zones on a timed cycle (Ctrl-C to stop)

Global ``--dry-run`` uses the MockValve instead of the real cloud API, so no
hardware or network is needed.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import signal
import sys
import threading
import time
from typing import Callable, Optional

import typer

from ragnarok.camera.base import CameraError, Detection, MotionSource
from ragnarok.camera.mock import MockCamera
from ragnarok.camera.reolink import ReolinkCamera
from ragnarok.config import Config, ConfigError, load_config
from ragnarok.valve.base import ValveController, ValveError
from ragnarok.valve.linktap import LinkTapValve
from ragnarok.valve.mock import MockValve

logger = logging.getLogger("ragnarok.cli")

app = typer.Typer(
    add_completion=False,
    help="Ragnarök — switch the LinkTap valves (zones) from the command line.",
)


class AppState:
    def __init__(self, dry_run: bool, env_path: str, config_path: str) -> None:
        self.dry_run = dry_run
        self.env_path = env_path
        self.config_path = config_path
        self._config: Optional[Config] = None

    @property
    def config(self) -> Config:
        if self._config is None:
            # In dry-run we only need the zone map, not real credentials.
            self._config = load_config(
                self.env_path, self.config_path, require_secrets=not self.dry_run
            )
        return self._config

    def controller(self) -> ValveController:
        cfg = self.config
        if self.dry_run:
            return MockValve(zones=list(cfg.zones))
        return LinkTapValve(
            username=cfg.username,
            api_key=cfg.api_key,
            gateway_id=cfg.gateway_id,
            zones=cfg.zones,
        )

    def camera(self) -> MotionSource:
        cfg = self.config
        if self.dry_run:
            return MockCamera()
        missing = cfg.camera.missing()
        if missing:
            raise ConfigError(
                "missing camera secrets: "
                + ", ".join(missing)
                + " — set them in .env (see .env.example)"
            )
        return ReolinkCamera(
            cfg.camera.host,
            cfg.camera.username,
            cfg.camera.password,
            channel=cfg.camera.channel,
        )


def _fail(message: str) -> "typer.Exit":
    typer.secho(f"error: {message}", fg=typer.colors.RED, err=True)
    return typer.Exit(code=1)


@app.callback()
def main(
    ctx: typer.Context,
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Use the mock valve — no network/hardware."
    ),
    env_path: str = typer.Option(".env", "--env", help="Path to the .env secrets file."),
    config_path: str = typer.Option(
        "config.yaml", "--config", help="Path to the zone-map config file."
    ),
    verbose: bool = typer.Option(False, "-v", "--verbose", help="Verbose logging."),
) -> None:
    # Line-buffer stdout so long-running commands stream in real time.
    with contextlib.suppress(Exception):
        sys.stdout.reconfigure(line_buffering=True)
    # Route logs to stdout (same stream as our prints). During `patrol`, a worker
    # thread logs valve ops while the main thread prints camera state; if these went
    # to two different streams sharing one fd offset (`patrol > log 2>&1`), the
    # racing writes could corrupt the file with NUL padding. One stream object is
    # GIL-safe for concurrent writes, so this keeps merged output clean.
    logging.basicConfig(
        level=logging.INFO if verbose or dry_run else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    ctx.obj = AppState(dry_run=dry_run, env_path=env_path, config_path=config_path)


@app.command("list")
def list_devices(ctx: typer.Context) -> None:
    """List gateways and taplinkers (ids / names / status) from the cloud API."""
    state: AppState = ctx.obj
    if state.dry_run:
        try:
            cfg = state.config
        except ConfigError as exc:
            raise _fail(str(exc))
        typer.echo("[dry-run] configured zones:")
        for name, tid in cfg.zones.items():
            typer.echo(f"  {name:<12} -> {tid}")
        return

    try:
        controller = state.controller()
        assert isinstance(controller, LinkTapValve)
        data = controller.get_all_devices()
    except (ConfigError, ValveError) as exc:
        raise _fail(str(exc))

    _print_devices(data)


def _print_devices(data: dict) -> None:
    devices = data.get("devices") or []
    if not devices:
        typer.echo("no devices returned.")
        return
    for gw in devices:
        gw_id = gw.get("gatewayId", "?")
        gw_name = gw.get("name", "")
        typer.secho(f"Gateway {gw_id} {gw_name}".rstrip(), fg=typer.colors.CYAN)
        for tl in gw.get("taplinker") or gw.get("taplinkers") or []:
            tid = tl.get("taplinkerId", "?")
            name = tl.get("taplinkerName") or tl.get("name", "")
            status = tl.get("status", "")
            typer.echo(f"  taplinker {tid}  {name}  {status}".rstrip())


@app.command("on")
def turn_on(
    ctx: typer.Context,
    zone: str = typer.Argument(..., help="Zone name from config.yaml (e.g. terrasse)."),
    minutes: Optional[int] = typer.Option(
        None, "--minutes", "-m", help="Run duration in minutes (1..1439)."
    ),
    eco: bool = typer.Option(False, "--eco", help="Enable eco/pulse mode."),
) -> None:
    """Open the valve of ZONE."""
    state: AppState = ctx.obj
    try:
        cfg = state.config
        run_minutes = minutes if minutes is not None else cfg.defaults.minutes
        run_eco = eco or cfg.defaults.eco
        controller = state.controller()
        controller.open(zone, minutes=run_minutes, eco=run_eco)
    except (ConfigError, ValveError) as exc:
        raise _fail(str(exc))
    typer.secho(
        f"opened {zone} for {run_minutes} min" + (" (eco)" if run_eco else ""),
        fg=typer.colors.GREEN,
    )


@app.command("off")
def turn_off(
    ctx: typer.Context,
    zone: str = typer.Argument(..., help="Zone name from config.yaml (e.g. terrasse)."),
) -> None:
    """Close the valve of ZONE."""
    state: AppState = ctx.obj
    try:
        state.controller().close(zone)
    except (ConfigError, ValveError) as exc:
        raise _fail(str(exc))
    typer.secho(f"closed {zone}", fg=typer.colors.GREEN)


def run_sequence(
    controller: ValveController,
    zones: list[str],
    *,
    period_s: float,
    burst_s: float,
    cycles: int = 0,
    sleep: Callable[[float], None] = time.sleep,
    on_fire: Optional[Callable[[str], None]] = None,
) -> int:
    """Fire ``zones`` in round-robin: open a zone for ``burst_s`` seconds, then
    move to the next zone so each activation *starts* ``period_s`` seconds apart.

    Runs ``cycles`` activations, or forever when ``cycles == 0`` (until the caller
    interrupts). Returns the number of activations performed. On exit (including
    KeyboardInterrupt) the currently-open valve is closed.

    The LinkTap instant mode has a 1-minute minimum, whole-minute duration, so the
    valve is opened with a ``ceil(burst_s / 60)``-minute *safety* auto-off and then
    closed explicitly after ``burst_s`` — the hardware auto-off only matters if our
    close call never happens (process killed, network gone).
    """
    safety_minutes = max(1, math.ceil(burst_s / 60))
    active: Optional[str] = None
    fired = 0
    try:
        idx = 0
        while cycles == 0 or fired < cycles:
            zone = zones[idx % len(zones)]
            if on_fire is not None:
                on_fire(zone)
            controller.open(zone, minutes=safety_minutes)
            active = zone
            sleep(burst_s)
            controller.close(zone)
            active = None
            fired += 1
            idx += 1
            if cycles and fired >= cycles:
                break
            sleep(max(0.0, period_s - burst_s))
    finally:
        if active is not None:
            try:
                controller.close(active)
            except ValveError as exc:
                logger.warning("failed to close %s on exit: %s", active, exc)
    return fired


@app.command("sequence")
def sequence(
    ctx: typer.Context,
    interval: float = typer.Option(
        5.0, "--interval", "-i", help="Minutes between activation starts."
    ),
    burst: float = typer.Option(
        20.0, "--burst", "-b", help="Seconds each zone stays open."
    ),
    cycles: int = typer.Option(
        0, "--cycles", "-c", help="Number of activations (0 = run until Ctrl-C)."
    ),
) -> None:
    """Alternate the configured zones on a timed cycle until Ctrl-C.

    Default: rotating_sprinkler on for 20s, 5 min later panning_sprinkler on for
    20s, and so on — alternating.
    """
    state: AppState = ctx.obj
    try:
        controller = state.controller()
        zones = controller.list_zones()
    except (ConfigError, ValveError) as exc:
        raise _fail(str(exc))
    if not zones:
        raise _fail("no zones configured")

    typer.echo(
        f"sequence: {' -> '.join(zones)} alternating — "
        f"{burst:g}s burst every {interval:g} min"
        + (f", {cycles} cycle(s)" if cycles else ", until Ctrl-C")
    )

    def announce(zone: str) -> None:
        typer.secho(f"firing {zone} for {burst:g}s", fg=typer.colors.GREEN)

    try:
        run_sequence(
            controller,
            zones,
            period_s=interval * 60.0,
            burst_s=burst,
            cycles=cycles,
            on_fire=announce,
        )
    except KeyboardInterrupt:
        typer.secho("\nstopped — valve closed.", fg=typer.colors.YELLOW)
        return
    except ValveError as exc:
        raise _fail(str(exc))
    typer.secho("sequence complete.", fg=typer.colors.GREEN)


class _SequenceStopped(Exception):
    """Internal signal: the sequence thread was asked to stop."""


async def _poll_camera(
    camera: MotionSource,
    interval_s: float,
    on_detection: Callable[[Detection], None],
) -> None:
    """Connect, then poll every ``interval_s`` seconds until cancelled."""
    await camera.connect()
    try:
        while True:
            detection = await camera.poll()
            on_detection(detection)
            await asyncio.sleep(interval_s)
    finally:
        with contextlib.suppress(Exception):
            await camera.close()


async def run_patrol(
    controller: ValveController,
    zones: list[str],
    camera: MotionSource,
    *,
    period_s: float,
    burst_s: float,
    cycles: int,
    cam_interval_s: float,
    on_fire: Optional[Callable[[str], None]] = None,
    on_detection: Optional[Callable[[Detection], None]] = None,
) -> int:
    """Run the valve sequence and camera polling concurrently.

    The sequence is synchronous (blocking ``requests`` + sleeps), so it runs in a
    worker thread; the camera poll loop runs on the event loop. A threading.Event
    interrupts the sequence's sleeps on shutdown.

    SIGINT/SIGTERM are handled on the loop (not via KeyboardInterrupt) so shutdown
    is deterministic even while the worker thread is blocked: the handler releases
    the thread (which closes the active valve) and cancels the poll loop. Returns
    the number of valve activations performed.
    """
    stop_event = threading.Event()
    fired = 0
    loop = asyncio.get_running_loop()

    def seq_sleep(seconds: float) -> None:
        # Sleeps up to `seconds`, but returns early (and aborts) once asked to stop.
        if stop_event.wait(seconds):
            raise _SequenceStopped

    def fire_on_loop(zone: str) -> None:
        # The sequence runs in a worker thread; route its prints onto the event
        # loop so all stdout writes happen on one thread (no buffer corruption).
        if on_fire is not None:
            loop.call_soon_threadsafe(on_fire, zone)

    def threaded_sequence() -> int:
        try:
            return run_sequence(
                controller,
                zones,
                period_s=period_s,
                burst_s=burst_s,
                cycles=cycles,
                sleep=seq_sleep,
                on_fire=fire_on_loop,
            )
        except _SequenceStopped:
            return 0

    seq_task = asyncio.create_task(asyncio.to_thread(threaded_sequence))
    cam_task = asyncio.create_task(
        _poll_camera(camera, cam_interval_s, on_detection or (lambda _d: None))
    )

    def request_stop() -> None:
        stop_event.set()  # release the sequence thread's current sleep
        cam_task.cancel()

    installed: list[int] = []
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
            loop.add_signal_handler(sig, request_stop)
            installed.append(sig)

    try:
        # Whichever finishes first ends the patrol: a finite sequence completing, a
        # stop signal, or a camera error. Surface any exception from the finisher.
        done, _pending = await asyncio.wait(
            {seq_task, cam_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in done:
            if task is cam_task and not task.cancelled():
                task.result()  # re-raise CameraError so the CLI reports it
    finally:
        for sig in installed:
            with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
                loop.remove_signal_handler(sig)
        request_stop()
        with contextlib.suppress(asyncio.CancelledError):
            await cam_task
        with contextlib.suppress(_SequenceStopped, ValveError):
            fired = await seq_task
    return fired


def _format_detection(det: Detection) -> str:
    ai = " ".join(f"{k}={'Y' if v else '-'}" for k, v in det.ai.items())
    return f"motion={'Y' if det.motion else '-'}  ai[{ai}]"


@app.command("patrol")
def patrol(
    ctx: typer.Context,
    interval: float = typer.Option(
        5.0, "--interval", "-i", help="Minutes between activation starts."
    ),
    burst: float = typer.Option(
        20.0, "--burst", "-b", help="Seconds each zone stays open."
    ),
    cycles: int = typer.Option(
        0, "--cycles", "-c", help="Number of activations (0 = run until Ctrl-C)."
    ),
    camera_interval: float = typer.Option(
        30.0, "--camera-interval", "-p", help="Seconds between camera polls."
    ),
) -> None:
    """Run the alternating valve sequence AND poll the camera concurrently.

    The sequence behaves exactly like ``ragnarok sequence``; the camera is polled
    every ``--camera-interval`` seconds (default 30s) in parallel. Ctrl-C stops both
    and closes the active valve.
    """
    state: AppState = ctx.obj
    try:
        controller = state.controller()
        zones = controller.list_zones()
        camera = state.camera()
    except (ConfigError, ValveError) as exc:
        raise _fail(str(exc))
    if not zones:
        raise _fail("no zones configured")

    typer.echo(
        f"patrol: zones {' -> '.join(zones)} ({burst:g}s every {interval:g} min)"
        f" + camera every {camera_interval:g}s — Ctrl-C to stop"
    )

    def announce(zone: str) -> None:
        typer.secho(f"firing {zone} for {burst:g}s", fg=typer.colors.GREEN)

    def show(det: Detection) -> None:
        color = typer.colors.MAGENTA if det.any() else typer.colors.BLUE
        typer.secho(f"camera: {_format_detection(det)}", fg=color)

    try:
        fired = asyncio.run(
            run_patrol(
                controller,
                zones,
                camera,
                period_s=interval * 60.0,
                burst_s=burst,
                cycles=cycles,
                cam_interval_s=camera_interval,
                on_fire=announce,
                on_detection=show,
            )
        )
    except KeyboardInterrupt:
        # Fallback if the loop signal handler couldn't be installed.
        typer.secho("\nstopped — valve closed.", fg=typer.colors.YELLOW)
        return
    except (ValveError, CameraError) as exc:
        raise _fail(str(exc))
    if cycles and fired >= cycles:
        typer.secho("patrol complete.", fg=typer.colors.GREEN)
    else:
        typer.secho("\nstopped — valve closed.", fg=typer.colors.YELLOW)


@app.command("serve")
def serve(
    ctx: typer.Context,
    host: str = typer.Option("0.0.0.0", "--host", help="Bind address (0.0.0.0 = LAN)."),
    port: int = typer.Option(8500, "--port", help="Port to listen on."),
    interval: float = typer.Option(5.0, "--interval", "-i", help="Minutes between activation starts."),
    burst: float = typer.Option(20.0, "--burst", "-b", help="Seconds each zone stays open."),
    motion_poll: float = typer.Option(2.0, "--motion-poll", help="Seconds between camera polls."),
) -> None:
    """Run the web server: phone UI, live video, and a WebSocket that pushes
    valve/motion events and starts/stops the patrol loop."""
    state: AppState = ctx.obj
    try:
        controller = state.controller()
        camera = state.camera()
    except (ConfigError, ValveError) as exc:
        raise _fail(str(exc))

    from ragnarok.server import create_app  # lazy: only needed for `serve`
    import uvicorn

    web_app = create_app(
        controller,
        camera,
        interval_min=interval,
        burst_s=burst,
        motion_poll_s=motion_poll,
    )
    typer.secho(
        f"Ragnarök server on http://{host}:{port}\n"
        f"  open on your phone:  http://<this-mac-ip>:{port}   (same Wi-Fi)",
        fg=typer.colors.GREEN,
    )
    uvicorn.run(web_app, host=host, port=port, log_level="warning")


@app.command("status")
def status(ctx: typer.Context) -> None:
    """Show the configured zones (and their resolved taplinker ids)."""
    state: AppState = ctx.obj
    try:
        cfg = state.config
    except ConfigError as exc:
        raise _fail(str(exc))
    mode = "dry-run (mock)" if state.dry_run else "linktap (cloud)"
    typer.echo(f"mode: {mode}")
    typer.echo("zones:")
    for name, tid in cfg.zones.items():
        typer.echo(f"  {name:<12} -> {tid}")


if __name__ == "__main__":
    app()
