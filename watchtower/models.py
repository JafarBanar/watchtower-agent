"""Pydantic data models shared across watchtower.

Three families of models live here:

* ``CheckConfig`` — what to monitor, loaded from YAML.
* ``CheckResult`` — what happened when a check ran.
* ``IncidentAssessment`` — the AI (or rule-based fallback) analysis of a
  state change, consumed by the alert channels.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class CheckConfig(BaseModel):
    """A single uptime/health check definition.

    Only ``name`` and ``url`` are required; everything else has a sensible
    default so a minimal YAML entry stays minimal.
    """

    name: str = Field(description="Unique, human-readable check name.")
    url: str = Field(description="URL to request.")
    method: str = Field(default="GET", description="HTTP method to use.")
    expect_status: int = Field(
        default=200, description="HTTP status code that counts as healthy."
    )
    timeout_s: float = Field(
        default=10.0, description="Request timeout in seconds."
    )
    max_latency_ms: Optional[float] = Field(
        default=None,
        description="Latency budget. Responses slower than this fail the check.",
    )
    expect_keyword: Optional[str] = Field(
        default=None,
        description="Substring that must appear in the response body.",
    )
    json_path: Optional[str] = Field(
        default=None,
        description='Dotted path into the JSON response body, e.g. "status.db".',
    )
    expect_value: Optional[str] = Field(
        default=None,
        description="Expected value (string-compared) at json_path. "
        "If omitted, the path merely has to exist.",
    )


class CheckResult(BaseModel):
    """The outcome of one execution of a check."""

    check: str = Field(description="Name of the check this result belongs to.")
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="When the check ran (UTC).",
    )
    ok: bool = Field(description="True if every assertion passed.")
    status_code: Optional[int] = Field(
        default=None, description="HTTP status code, if a response was received."
    )
    latency_ms: float = Field(description="Round-trip time in milliseconds.")
    error: Optional[str] = Field(
        default=None, description="Transport-level error (DNS, timeout, ...)."
    )
    detail: Optional[str] = Field(
        default=None, description="Which assertion failed and why."
    )


class Severity(str, Enum):
    """How bad an incident is, as classified by the analyzer."""

    INFO = "info"
    DEGRADED = "degraded"
    OUTAGE = "outage"


class IncidentAssessment(BaseModel):
    """A human-readable analysis of an incident or recovery.

    Produced either by Claude (structured output) or by the rule-based
    fallback in :mod:`watchtower.analyze`. This is exactly what gets sent
    through the alert channels.
    """

    severity: Severity = Field(
        description="info (recovery/notice), degraded (slow or flaky), "
        "or outage (hard failure)."
    )
    title: str = Field(description="One-line headline for the alert.")
    summary: str = Field(
        description="2-4 plain-English sentences describing what happened, "
        "written for a reader who has not seen the raw data."
    )
    probable_cause: str = Field(
        description="Most likely cause, inferred from the evidence available."
    )
    suggested_actions: list[str] = Field(
        description="Concrete next steps, most useful first."
    )
