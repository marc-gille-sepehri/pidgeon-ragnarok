# Ragnarök — LinkTap Connector + CLI

First building block of **Ragnarök** (camera-based pigeon defense): a connector and
small CLI to switch the two valves (zones) of a LinkTap device from code.

Valve control sits behind a provider-agnostic `ValveController` interface, so the
later pipeline depends only on the interface — never on LinkTap directly — and can be
tested against a mock.

## Install

```bash
pip install -e .          # runtime
pip install -e '.[dev]'   # + test deps (pytest)
```

This installs the `ragnarok` entry point.

## Setup

1. **Get an API key.** Generate it on the official LinkTap developer page:
   <https://www.link-tap.com/#!/api-for-developers>. Authentication uses your LinkTap
   e-mail (username) plus this API key on every request.

2. **Fill in secrets.** Copy `.env.example` to `.env`:

   ```bash
   cp .env.example .env
   ```

   ```
   LINKTAP_USERNAME=you@email.de
   LINKTAP_API_KEY=xxxxxxxx
   LINKTAP_GATEWAY_ID=xxxxxxxxxxxxxxxx
   ```

3. **Find your gateway / taplinker ids.** Copy `config.example.yaml` to `config.yaml`,
   then run `ragnarok list` to discover the `gatewayId` and the per-output
   `taplinkerId`s (a two-zone device exposes one id per output, suffixed `_1` / `_2`).

4. **Map zones.** Put speaking zone names into `config.yaml`:

   ```yaml
   zones:
     terrasse: "<taplinkerId>_1"
     garten:   "<taplinkerId>_2"
   defaults:
     minutes: 1
     eco: false
   ```

   The CLI and pipeline work only with names (`terrasse`), never with raw ids.

> `.env` and `config.yaml` hold your secrets/ids and are git-ignored.

## Usage

```bash
ragnarok list                          # gateways + taplinkers (ids / names / status)
ragnarok on terrasse --minutes 1       # open a zone's valve for N minutes
ragnarok on garten --eco               # open with eco/pulse mode
ragnarok off terrasse                  # close a zone's valve
ragnarok status                        # show configured zones

ragnarok --dry-run on terrasse         # use the mock — no network / hardware
```

Global options: `--dry-run` (use `MockValve`), `--env PATH`, `--config PATH`, `-v`.

### Timed alternating sequence

Run the configured zones in round-robin: each zone opens for a short burst, and
activations start a fixed interval apart. Runs in the foreground — **Ctrl-C stops it
and closes the active valve**.

```bash
ragnarok sequence                          # default: 20s burst every 5 min, alternating
ragnarok sequence -i 5 -b 20               # explicit: --interval min, --burst sec
ragnarok sequence -c 6                      # stop after 6 activations
ragnarok --dry-run sequence -i 0.02 -b 0.5 -c 4   # quick offline preview
```

Default behaviour: `rotating_sprinkler` on for 20s, then 5 minutes later
`panning_sprinkler` on for 20s, alternating indefinitely.

> **20s vs. the API minimum.** LinkTap instant mode only accepts whole minutes with a
> 1-minute minimum, so a burst can't be expressed as a native duration. The sequence
> opens the valve with a 1-minute hardware auto-off (safety net) and closes it
> explicitly after the burst. If the process is killed mid-burst, the valve still
> auto-closes within a minute.

### Patrol — sequence + camera together

Run the valve sequence **and** poll a Reolink camera concurrently. The sequence is
identical to `sequence`; the camera is polled every `--camera-interval` seconds
(default 30s) in parallel. Ctrl-C stops both and closes the active valve.

```bash
ragnarok patrol                            # 20s/5min valve cycle + camera every 30s
ragnarok patrol -p 30                       # explicit camera poll interval (seconds)
ragnarok --dry-run patrol -i 0.05 -b 1 -p 1 # offline preview (mock valve + mock camera)
```

Camera setup: add the Reolink secrets to `.env` (the camera is on your LAN):

```
REOLINK_HOST=192.168.8.216
REOLINK_USER=admin
REOLINK_PASSWORD=xxxxxxxx
# REOLINK_CHANNEL=0
```

Each poll prints motion + AI detections, e.g. `camera: motion=Y  ai[people=- vehicle=- dog_cat=-]`.

Implementation note: the synchronous valve sequence runs in a worker thread while the
async camera poll loop (`reolink_aio`) runs on the event loop; SIGINT/SIGTERM are
handled on the loop so shutdown reliably closes the valve. Detection is **not** wired
to the valves yet — that's the next building block; both sit behind the
`ValveController` / `MotionSource` interfaces so the trigger logic can be added without
touching either backend.

## Server + phone UI

A small FastAPI server with a tactical black phone UI: start/stop the patrol loop,
watch live video, and get water on/off + motion events pushed in real time over a
WebSocket.

```bash
ragnarok serve                       # binds 0.0.0.0:8500 (reachable from your phone)
ragnarok serve --port 8080
ragnarok --dry-run serve             # mock valve + mock camera, no hardware
```

Then open **`http://<your-mac-ip>:8500`** on a phone on the same Wi-Fi (find the IP
with `ipconfig getifaddr en0`). The UI has a big START/STOP PATROL button, a live MJPEG
feed, motion/patrol status tiles, and a streaming event log.

What's exposed:

| Endpoint | Purpose |
| --- | --- |
| `GET /` | the phone UI (single self-contained page) |
| `GET /video` | MJPEG stream (camera snapshots, `multipart/x-mixed-replace`) |
| `WS /ws` | pushes `hello` / `patrol` / `valve` / `motion` / `camera` / `error` events; accepts `{"cmd":"start"}` / `{"cmd":"stop"}` |
| `GET /api/state`, `POST /api/patrol/{start,stop}` | REST equivalents |

### Patrol logic (server)

While patrol is running, the unit of action is a **sequence**: tap 1 for `--burst`
seconds, then tap 2 for `--burst` seconds (fired back-to-back — the LinkTap cloud API
won't open two taps within 15s of each other). A sequence is triggered by **either**:

- **motion** — any detected motion/AI fires a sequence immediately, or
- **the timer** — an idle yard still gets a sequence every `--interval` minutes (default 5).

After each sequence it waits for whichever comes first. Every sequence is tagged with
its trigger (`motion` / `scheduled` / `manual` / `start`) in the event log. The
**BURST BOTH** button runs the same sequence on demand (`manual`).

Architecture: a `CameraService` polls the camera continuously (every `--motion-poll`
seconds, default 2s), broadcasts motion, serves video frames, and calls
`PatrolService.notify_motion()`; the `PatrolService` owns the start/stoppable loop and
decides when to water. Both push through a `Hub` that fans events out to every
connected WebSocket. Logs are routed to stdout (single stream) so `serve > log 2>&1`
stays clean. The video pane shows a shipped `nosignal.jpg` placeholder when running
against the mock camera.

> The terminal `ragnarok patrol` / `sequence` commands keep their original simple
> timed-alternation behavior; the motion-reactive logic lives in the server.

Clean errors are reported for: missing config, unknown zone, HTTP failure,
`result != "ok"`, and rate-limit violations.

### Rate limit

The LinkTap cloud API rejects calls made less than **15 seconds** apart. The client
guards against this: by default it waits the remaining time before the next call
(construct `LinkTapValve(..., wait_on_rate_limit=False)` to fail fast instead).

## Architecture

```
ragnarok/
  config.py            # secrets from .env + zone map from config.yaml
  valve/
    base.py            # ValveController interface (Protocol) + ValveError
    linktap.py         # LinkTapValve(ValveController) -> cloud API
    mock.py            # MockValve(ValveController) -> records calls, for dev/tests
  camera/
    base.py            # MotionSource interface (Protocol) + Detection + CameraError
    reolink.py         # ReolinkCamera(MotionSource) -> reolink_aio (LAN, async)
    mock.py            # MockCamera(MotionSource) -> scripted detections, for dev/tests
  server/
    app.py             # FastAPI app: UI + /video MJPEG + /ws WebSocket
    service.py         # CameraService (motion push) + PatrolService (watering loop)
    hub.py             # WebSocket broadcast hub
    static/index.html  # tactical black phone UI
  cli.py               # Typer app (list / on / off / status / sequence / patrol / serve)
```

The gateway also exposes a **local HTTP API** (lower latency, no internet). It is not
implemented yet but can be added later as a second `ValveController` behind the same
interface, with no change to callers.

## LinkTap API (reference)

Base URL: `https://www.link-tap.com/api`

- `POST /getAllDevices` — gateways + taplinkers (used by `ragnarok list`).
- `POST /activateInstantMode` — switch a valve. Body: `username`, `apiKey`,
  `gatewayId`, `taplinkerId`, `action` (`true`=on / `false`=off),
  `duration` (minutes; `0`=off, `1..1439`=on), optional `eco`, `ecoOn`, `ecoOff`,
  `autoBack`.
- Success response contains `{"result": "ok", ...}`; anything else is treated as an error.

## Tests

```bash
pytest
```

Tests mock the HTTP layer and run fully offline — the real API is never contacted.
