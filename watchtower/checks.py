"""Execute a single health check and return a :class:`CheckResult`.

Design rule: :func:`run_check` never raises. Whatever goes wrong — DNS
failure, timeout, bad JSON, assertion mismatch — it comes back as a
``CheckResult`` with ``ok=False`` and enough context for the analyzer to
work with. The monitoring loop must survive anything a target does.
"""

from __future__ import annotations

import time
from typing import Any

import requests

from .models import CheckConfig, CheckResult

USER_AGENT = "watchtower-agent/0.1 (+https://github.com/jafarbanar/watchtower-agent)"


def _resolve_json_path(data: Any, dotted_path: str) -> Any:
    """Walk *data* along a simple dotted path like ``"status.db"``.

    Path segments index into dicts by key; purely numeric segments index
    into lists. Raises ``KeyError`` with a readable message when a segment
    cannot be resolved.
    """
    current = data
    for segment in dotted_path.split("."):
        if isinstance(current, dict):
            if segment not in current:
                raise KeyError(f"key '{segment}' not found")
            current = current[segment]
        elif isinstance(current, list) and segment.isdigit():
            index = int(segment)
            if index >= len(current):
                raise KeyError(f"index {index} out of range")
            current = current[index]
        else:
            raise KeyError(
                f"cannot descend into {type(current).__name__} with '{segment}'"
            )
    return current


def run_check(config: CheckConfig) -> CheckResult:
    """Run one check and return its result. Never raises."""
    started = time.perf_counter()
    try:
        response = requests.request(
            method=config.method,
            url=config.url,
            timeout=config.timeout_s,
            headers={"User-Agent": USER_AGENT},
        )
    except requests.RequestException as exc:
        latency_ms = (time.perf_counter() - started) * 1000.0
        return CheckResult(
            check=config.name,
            ok=False,
            status_code=None,
            latency_ms=round(latency_ms, 1),
            error=f"{type(exc).__name__}: {exc}",
        )

    latency_ms = round((time.perf_counter() - started) * 1000.0, 1)

    def _fail(detail: str) -> CheckResult:
        return CheckResult(
            check=config.name,
            ok=False,
            status_code=response.status_code,
            latency_ms=latency_ms,
            detail=detail,
        )

    if response.status_code != config.expect_status:
        return _fail(
            f"expected HTTP {config.expect_status}, got {response.status_code}"
        )

    if config.max_latency_ms is not None and latency_ms > config.max_latency_ms:
        return _fail(
            f"latency {latency_ms:.0f}ms exceeded budget of "
            f"{config.max_latency_ms:.0f}ms"
        )

    if config.expect_keyword is not None and config.expect_keyword not in response.text:
        return _fail(f"keyword '{config.expect_keyword}' not found in response body")

    if config.json_path is not None:
        try:
            body = response.json()
        except ValueError:
            return _fail("response body is not valid JSON")
        try:
            value = _resolve_json_path(body, config.json_path)
        except KeyError as exc:
            return _fail(f"json_path '{config.json_path}' failed: {exc}")
        if config.expect_value is not None and str(value) != config.expect_value:
            return _fail(
                f"json_path '{config.json_path}' is '{value}', "
                f"expected '{config.expect_value}'"
            )

    return CheckResult(
        check=config.name,
        ok=True,
        status_code=response.status_code,
        latency_ms=latency_ms,
    )
