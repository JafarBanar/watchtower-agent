"""Turn a state change into a human-readable :class:`IncidentAssessment`.

The deterministic monitoring code decides *when* something is worth
alerting on (ok -> fail, fail -> ok). This module only decides *what to
say about it*: it bundles the evidence (current result, recent history,
check configuration) and asks Claude for a structured assessment in a
single API call.

If the Claude API is unreachable, rate-limited, or misconfigured, the
alert still goes out — :func:`fallback_assessment` produces a rule-based
assessment from the same evidence. Monitoring must never depend on the
LLM being up.
"""

from __future__ import annotations

import logging
from typing import Literal, Optional

from .models import CheckConfig, CheckResult, IncidentAssessment, Severity

MODEL = "claude-opus-4-8"
HISTORY_LIMIT = 10

log = logging.getLogger(__name__)

Event = Literal["failure", "recovery"]

_SYSTEM_PROMPT = (
    "You are the incident analyst for a small team's uptime monitor. "
    "You receive evidence about a single monitored endpoint that just failed "
    "or recovered. Write for a busy engineer reading an SMS or email: plain "
    "English, no jargon dumps, no hedging boilerplate. Classify severity as "
    "'outage' for hard failures (connection errors, 5xx, wrong status), "
    "'degraded' for soft failures (latency budget exceeded, missing keyword "
    "or JSON field on an otherwise-up service), and 'info' for recoveries. "
    "Base the probable cause strictly on the evidence given — say what the "
    "evidence suggests, not what it cannot rule out."
)


def build_evidence(
    event: Event,
    result: CheckResult,
    history: list[CheckResult],
    config: Optional[CheckConfig] = None,
) -> str:
    """Assemble the plain-text evidence bundle sent to the analyzer."""
    lines = [f"Event: the check just transitioned ({event}).", ""]

    if config is not None:
        lines.append("Check configuration:")
        lines.append(f"  name: {config.name}")
        lines.append(f"  target: {config.method} {config.url}")
        lines.append(f"  expected status: {config.expect_status}")
        if config.max_latency_ms is not None:
            lines.append(f"  latency budget: {config.max_latency_ms:.0f}ms")
        if config.expect_keyword is not None:
            lines.append(f"  required keyword: {config.expect_keyword!r}")
        if config.json_path is not None:
            expected = config.expect_value if config.expect_value else "(must exist)"
            lines.append(f"  json assertion: {config.json_path} == {expected}")
        lines.append("")

    lines.append("Current result:")
    lines.append(f"  time: {result.timestamp.isoformat()}")
    lines.append(f"  ok: {result.ok}")
    lines.append(f"  status code: {result.status_code}")
    lines.append(f"  latency: {result.latency_ms:.0f}ms")
    if result.error:
        lines.append(f"  transport error: {result.error}")
    if result.detail:
        lines.append(f"  failed assertion: {result.detail}")
    lines.append("")

    lines.append(f"Last {len(history)} results (oldest first):")
    for item in history:
        marker = "OK  " if item.ok else "FAIL"
        extra = item.error or item.detail or ""
        lines.append(
            f"  {item.timestamp.isoformat()}  {marker}  "
            f"status={item.status_code}  {item.latency_ms:.0f}ms  {extra}".rstrip()
        )
    return "\n".join(lines)


def analyze_incident(
    event: Event,
    result: CheckResult,
    history: list[CheckResult],
    config: Optional[CheckConfig] = None,
) -> IncidentAssessment:
    """Ask Claude for a structured assessment; fall back to rules on failure.

    One API call produces both the severity classification and the narrative
    summary — ``IncidentAssessment`` carries all of it, parsed and validated
    by the SDK.
    """
    import anthropic  # imported here so the CLI stays usable without a configured key

    evidence = build_evidence(event, result, history, config)

    try:
        client = anthropic.Anthropic()
        response = client.messages.parse(
            model=MODEL,
            max_tokens=2048,
            system=_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": evidence}],
            output_format=IncidentAssessment,
        )
        assessment = response.parsed_output
        if assessment is not None:
            return assessment
        log.warning("Claude returned no parseable assessment; using fallback.")
    except anthropic.RateLimitError:
        log.warning("Claude API rate-limited; using rule-based fallback.")
    except anthropic.APIConnectionError as exc:
        log.warning("Cannot reach Claude API (%s); using rule-based fallback.", exc)
    except anthropic.APIStatusError as exc:
        log.warning(
            "Claude API error %s (%s); using rule-based fallback.",
            exc.status_code,
            exc.message,
        )
    except Exception as exc:  # e.g. missing/unresolvable credentials
        log.warning("Incident analysis failed (%s); using rule-based fallback.", exc)

    return fallback_assessment(event, result, history)


def fallback_assessment(
    event: Event,
    result: CheckResult,
    history: list[CheckResult],
) -> IncidentAssessment:
    """Rule-based assessment used when the Claude API is unavailable.

    Less insightful than the AI analysis, but always available — the alert
    goes out either way.
    """
    if event == "recovery":
        fail_streak = _trailing_failures(history[:-1]) if history else 0
        streak_note = (
            f" after {fail_streak} consecutive failed check(s)"
            if fail_streak
            else ""
        )
        return IncidentAssessment(
            severity=Severity.INFO,
            title=f"{result.check} has recovered",
            summary=(
                f"{result.check} is passing again{streak_note}. The latest "
                f"probe returned status {result.status_code} in "
                f"{result.latency_ms:.0f}ms. No further action is required "
                "unless the failures recur."
            ),
            probable_cause="Not determined (AI analysis unavailable).",
            suggested_actions=[
                "Review the failure window in the history to confirm the root cause.",
                "Watch the next few check cycles for flapping.",
            ],
        )

    # Failure path: latency/keyword/JSON problems on a live endpoint are
    # degradation; everything else (no response, wrong status) is an outage.
    is_soft_failure = (
        result.status_code is not None
        and result.detail is not None
        and result.error is None
        and "expected HTTP" not in result.detail
    )
    severity = Severity.DEGRADED if is_soft_failure else Severity.OUTAGE

    what_failed = result.error or result.detail or "the check failed"
    return IncidentAssessment(
        severity=severity,
        title=f"{result.check} check failed",
        summary=(
            f"{result.check} just went from healthy to failing: {what_failed}. "
            f"The probe took {result.latency_ms:.0f}ms"
            + (
                f" and returned status {result.status_code}."
                if result.status_code is not None
                else " and received no HTTP response."
            )
        ),
        probable_cause="Not determined (AI analysis unavailable).",
        suggested_actions=[
            "Hit the endpoint manually to confirm the failure.",
            "Check the service's logs and recent deploys around the failure time.",
            "Verify upstream dependencies (DNS, load balancer, database).",
        ],
    )


def _trailing_failures(history: list[CheckResult]) -> int:
    """Count consecutive failures at the end of *history*."""
    count = 0
    for item in reversed(history):
        if item.ok:
            break
        count += 1
    return count
