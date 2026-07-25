"""watchtower-agent: AI-powered uptime monitoring with readable alerts."""

from .models import CheckConfig, CheckResult, IncidentAssessment, Severity

__version__ = "0.1.0"

__all__ = [
    "CheckConfig",
    "CheckResult",
    "IncidentAssessment",
    "Severity",
    "__version__",
]
