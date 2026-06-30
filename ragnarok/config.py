"""Configuration loading.

Secrets come from ``.env`` (environment), the zone map and defaults from
``config.yaml``. No keys or ids ever live in code.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml
from dotenv import load_dotenv


class ConfigError(Exception):
    """Raised when configuration is missing or malformed."""


@dataclass
class Defaults:
    minutes: int = 1
    eco: bool = False


@dataclass
class CameraConfig:
    """Reolink camera secrets (from .env). Optional — only the ``patrol`` command
    needs them, and ``--dry-run`` never does."""

    host: str = ""
    username: str = ""
    password: str = ""
    channel: int = 0

    def missing(self) -> list[str]:
        return [
            name
            for name, value in (
                ("REOLINK_HOST", self.host),
                ("REOLINK_USER", self.username),
                ("REOLINK_PASSWORD", self.password),
            )
            if not value
        ]


@dataclass
class Config:
    username: str
    api_key: str
    gateway_id: str
    zones: dict[str, str]
    defaults: Defaults
    camera: CameraConfig


def load_config(
    env_path: str | os.PathLike | None = ".env",
    config_path: str | os.PathLike | None = "config.yaml",
    *,
    require_secrets: bool = True,
) -> Config:
    """Load secrets from ``.env`` and the zone map from ``config.yaml``.

    Either path may be ``None`` to skip that source (e.g. rely on the ambient
    environment). With ``require_secrets=False`` (used by ``--dry-run``) the
    LinkTap secrets are optional, so the mock can run without any credentials.
    Raises :class:`ConfigError` with a clear message on any problem.
    """
    if env_path is not None and Path(env_path).is_file():
        load_dotenv(env_path)

    username = os.environ.get("LINKTAP_USERNAME", "")
    api_key = os.environ.get("LINKTAP_API_KEY", "")
    gateway_id = os.environ.get("LINKTAP_GATEWAY_ID", "")

    if require_secrets:
        missing = [
            name
            for name, value in (
                ("LINKTAP_USERNAME", username),
                ("LINKTAP_API_KEY", api_key),
                ("LINKTAP_GATEWAY_ID", gateway_id),
            )
            if not value
        ]
        if missing:
            raise ConfigError(
                "missing secrets: "
                + ", ".join(missing)
                + " — set them in .env (see .env.example)"
            )

    zones, defaults = _load_yaml(config_path)

    camera = CameraConfig(
        host=os.environ.get("REOLINK_HOST", ""),
        username=os.environ.get("REOLINK_USER", ""),
        password=os.environ.get("REOLINK_PASSWORD", ""),
        channel=int(os.environ.get("REOLINK_CHANNEL", "0") or "0"),
    )

    return Config(
        username=username,
        api_key=api_key,
        gateway_id=gateway_id,
        zones=zones,
        defaults=defaults,
        camera=camera,
    )


def _load_yaml(config_path: str | os.PathLike | None) -> tuple[dict[str, str], Defaults]:
    if config_path is None:
        return {}, Defaults()
    path = Path(config_path)
    if not path.is_file():
        raise ConfigError(
            f"config file not found: {path} — copy config.example.yaml to {path}"
        )
    try:
        raw = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"could not parse {path}: {exc}") from exc

    zones_raw = raw.get("zones") or {}
    if not isinstance(zones_raw, dict) or not zones_raw:
        raise ConfigError(f"{path}: 'zones' must be a non-empty mapping of name -> taplinkerId")
    zones = {str(name): str(tid) for name, tid in zones_raw.items()}

    defaults_raw = raw.get("defaults") or {}
    defaults = Defaults(
        minutes=int(defaults_raw.get("minutes", 1)),
        eco=bool(defaults_raw.get("eco", False)),
    )
    return zones, defaults
