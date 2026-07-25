"""Pluggable alert channels.

Every notifier implements the :class:`Notifier` protocol: it receives the
finished :class:`IncidentAssessment` plus the triggering
:class:`CheckResult` and delivers them somewhere. The console notifier is
always active; SMTP and Twilio are enabled via the ``alerts`` section of
the config file.

The Twilio SDK is imported lazily inside ``TwilioNotifier.send`` so the
package installs and runs without ``twilio`` present — it is an optional
dependency.
"""

from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage
from typing import Protocol

from .config import SmtpConfig, TwilioConfig
from .models import CheckResult, IncidentAssessment

log = logging.getLogger(__name__)

#: Maximum SMS body length. Twilio accepts up to 1600 characters in a single
#: message resource; we stay well under it so the alert reads as one text.
SMS_MAX_LEN = 480


class Notifier(Protocol):
    """Anything that can deliver an incident assessment."""

    def send(self, assessment: IncidentAssessment, result: CheckResult) -> None:
        """Deliver *assessment* for the check that produced *result*."""
        ...


class ConsoleNotifier:
    """Print the assessment to stdout. Always enabled."""

    def send(self, assessment: IncidentAssessment, result: CheckResult) -> None:
        bar = "=" * 72
        lines = [
            bar,
            f"  WATCHTOWER ALERT  [{assessment.severity.value.upper()}]  "
            f"{assessment.title}",
            bar,
            f"  Check:    {result.check}",
            f"  Time:     {result.timestamp.isoformat()}",
            f"  Status:   {result.status_code}   Latency: {result.latency_ms:.0f}ms",
            "",
            f"  {assessment.summary}",
            "",
            f"  Probable cause: {assessment.probable_cause}",
            "  Suggested actions:",
        ]
        lines += [
            f"    {i}. {action}"
            for i, action in enumerate(assessment.suggested_actions, start=1)
        ]
        lines.append(bar)
        print("\n".join(lines))


class SmtpNotifier:
    """Send the assessment as a plain-text email via SMTP.

    Credentials are read at send time from the environment variables named
    in the config (``user_env`` / ``password_env``); if either is unset the
    connection is attempted without authentication, which suits local
    relays.
    """

    def __init__(self, config: SmtpConfig) -> None:
        self._config = config

    def send(self, assessment: IncidentAssessment, result: CheckResult) -> None:
        cfg = self._config
        message = EmailMessage()
        message["Subject"] = (
            f"[watchtower/{assessment.severity.value}] {assessment.title}"
        )
        message["From"] = cfg.from_addr
        message["To"] = cfg.to
        actions = "\n".join(f"  - {a}" for a in assessment.suggested_actions)
        message.set_content(
            f"Check:   {result.check}\n"
            f"Time:    {result.timestamp.isoformat()}\n"
            f"Status:  {result.status_code}   Latency: {result.latency_ms:.0f}ms\n\n"
            f"{assessment.summary}\n\n"
            f"Probable cause: {assessment.probable_cause}\n\n"
            f"Suggested actions:\n{actions}\n"
        )

        user = os.environ.get(cfg.user_env)
        password = os.environ.get(cfg.password_env)
        try:
            if cfg.port == 465:
                with smtplib.SMTP_SSL(cfg.host, cfg.port, timeout=15) as server:
                    if user and password:
                        server.login(user, password)
                    server.send_message(message)
            else:
                with smtplib.SMTP(cfg.host, cfg.port, timeout=15) as server:
                    server.starttls()
                    if user and password:
                        server.login(user, password)
                    server.send_message(message)
        except (OSError, smtplib.SMTPException) as exc:
            # An alert channel failing must not take down the monitor.
            log.error("SMTP alert delivery failed: %s", exc)


class TwilioNotifier:
    """Send the assessment as an SMS via Twilio.

    The ``twilio`` package is optional and imported only when a message is
    actually sent; account SID and auth token come from the
    ``TWILIO_ACCOUNT_SID`` / ``TWILIO_AUTH_TOKEN`` environment variables.
    """

    def __init__(self, config: TwilioConfig) -> None:
        self._config = config

    def send(self, assessment: IncidentAssessment, result: CheckResult) -> None:
        try:
            from twilio.rest import Client  # lazy: twilio is an optional extra
        except ImportError as exc:
            raise RuntimeError(
                "SMS alerts are configured but the 'twilio' package is not "
                "installed. Install it with: pip install twilio"
            ) from exc

        sid = os.environ.get("TWILIO_ACCOUNT_SID")
        token = os.environ.get("TWILIO_AUTH_TOKEN")
        if not sid or not token:
            log.error(
                "SMS alert skipped: TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN "
                "environment variables are not set."
            )
            return

        body = (
            f"[{assessment.severity.value.upper()}] {assessment.title}\n"
            f"{assessment.summary}"
        )
        if len(body) > SMS_MAX_LEN:
            body = body[: SMS_MAX_LEN - 3] + "..."

        try:
            Client(sid, token).messages.create(
                body=body,
                from_=self._config.from_number,
                to=self._config.to_number,
            )
        except Exception as exc:  # Twilio raises its own exception hierarchy
            log.error("SMS alert delivery failed: %s", exc)
