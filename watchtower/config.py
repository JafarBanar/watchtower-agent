"""Load and validate the YAML configuration file.

The config has two sections::

    checks:   # required, list of CheckConfig
      - name: ...
        url: ...
    alerts:   # optional
      smtp:   {host, port, from, to, user_env, password_env}
      twilio: {from_number, to_number}

Credentials never live in the file: SMTP credentials are read from the
environment variables *named* by ``user_env`` / ``password_env``, and the
Twilio SID/token come from ``TWILIO_ACCOUNT_SID`` / ``TWILIO_AUTH_TOKEN``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import yaml
from pydantic import BaseModel, Field, ValidationError

from .models import CheckConfig


class SmtpConfig(BaseModel):
    """SMTP alert channel settings (credentials come from env vars)."""

    host: str
    port: int = 587
    from_addr: str = Field(alias="from")
    to: str
    user_env: str = Field(
        default="SMTP_USER",
        description="Name of the env var holding the SMTP username.",
    )
    password_env: str = Field(
        default="SMTP_PASSWORD",
        description="Name of the env var holding the SMTP password.",
    )

    model_config = {"populate_by_name": True}


class TwilioConfig(BaseModel):
    """Twilio SMS alert channel settings.

    The account SID and auth token are always read from the
    ``TWILIO_ACCOUNT_SID`` and ``TWILIO_AUTH_TOKEN`` environment variables.
    """

    from_number: str
    to_number: str


class AlertsConfig(BaseModel):
    """Optional alert channel configuration."""

    smtp: Optional[SmtpConfig] = None
    twilio: Optional[TwilioConfig] = None


class AppConfig(BaseModel):
    """Top-level configuration: the checks to run plus alert channels."""

    checks: list[CheckConfig] = Field(min_length=1)
    alerts: Optional[AlertsConfig] = None


class ConfigError(Exception):
    """Raised when the config file is missing, unreadable, or invalid."""


def load_config(path: str | Path) -> AppConfig:
    """Read *path*, parse it as YAML, and validate it into an ``AppConfig``.

    Raises :class:`ConfigError` with a readable message on any problem so the
    CLI can print it and exit instead of showing a traceback.
    """
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"Config file not found: {path}")

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError(f"{path} must contain a YAML mapping at the top level.")

    try:
        return AppConfig.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(f"Invalid configuration in {path}:\n{exc}") from exc
