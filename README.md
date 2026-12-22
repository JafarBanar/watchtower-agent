# watchtower-agent

An uptime monitor that sends a short explanation of what failed, on the console, by email or by SMS.

## The problem

A typical uptime alert says "HTTP 503 on /health" and leaves the on-call person to work out what it means and what to do first. In watchtower-agent, deterministic code decides *when* something is wrong, and Claude writes what failed, the likely cause given the evidence, and the first things worth trying.

## What it does

- **Runs health checks from a YAML config**: status code, latency budget, keyword-in-body, and JSON field assertions (dotted paths like `status.db`) against any HTTP endpoint.
- **Stores history in SQLite** (stdlib, zero setup) and detects state changes. You get one alert on `ok → fail` and one on `fail → ok`, and none while something stays broken.
- **Analyzes each incident with Claude** in a single structured-output API call: severity classification (`info` / `degraded` / `outage`), a plain-English summary, a probable cause grounded in the evidence (current failure, recent history, check config), and suggested next steps.
- **Delivers through pluggable channels**: console always, SMTP email and Twilio SMS optionally.
- **Falls back to rule-based analysis** whenever the Claude API is unavailable, so an alert is still produced.
- **Ships a simulator** that replays a canned outage through the pipeline.

This is the rule-based alert that `simulate` prints for the bundled outage when no API key is set. With a key, Claude writes the title, summary, cause and actions. The SMS carries the severity, title and summary.

```
========================================================================
  WATCHTOWER ALERT  [OUTAGE]  checkout-api check failed
========================================================================
  Check:    checkout-api
  Time:     2026-07-24T09:02:00+00:00
  Status:   503   Latency: 2480ms

  checkout-api just went from healthy to failing: expected HTTP 200, got 503. The probe took 2480ms and returned status 503.

  Probable cause: Not determined (AI analysis unavailable).
  Suggested actions:
    1. Hit the endpoint manually to confirm the failure.
    2. Check the service's logs and recent deploys around the failure time.
    3. Verify upstream dependencies (DNS, load balancer, database).
========================================================================
```

## Design decisions

- **The LLM writes the story; deterministic code decides when to alert.** State-change detection, scheduling, and delivery never involve a model. Claude only describes an incident that the code has already detected, so a model error can affect the text and severity label but not whether an alert fires.
- **Monitoring never depends on the LLM being up.** Every Claude call is wrapped: rate limits, connection failures, API errors, and missing credentials all degrade to a rule-based assessment built from the same evidence. That alert says less, but it is still sent.
- **One API call per incident.** Severity and narrative come from a single `messages.parse` call with a Pydantic schema.
- **Secrets stay in the environment.** The YAML config names *which* env vars hold SMTP credentials; Twilio and Anthropic keys are read from their standard env vars. Those credentials are not written to the config or the database.

## Quickstart

```bash
git clone https://github.com/JafarBanar/watchtower-agent.git
cd watchtower-agent
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

export ANTHROPIC_API_KEY=sk-ant-...   # or copy .env.example to .env and load it

# Run the example checks once
python -m watchtower check --config examples/checks.example.yaml

# Watch a simulated outage flow through detection -> AI analysis -> alert
python -m watchtower simulate --file examples/simulated_outage.json

# Monitor continuously, one cycle per minute
python -m watchtower watch --config examples/checks.example.yaml --interval 60

# Uptime and latency stats from recorded history
python -m watchtower report
```

The simulator uses an in-memory database and the console notifier only, so it is safe to run anywhere. Without an `ANTHROPIC_API_KEY` everything still works, and you see the rule-based fallback instead of the AI analysis.

## Configuration

Full reference (see [`examples/checks.example.yaml`](examples/checks.example.yaml) for a commented copy):

```yaml
checks:                      # required, at least one
  - name: api-health         # unique name, used in alerts and history
    url: https://api.example.com/health
    method: GET              # default GET
    expect_status: 200       # default 200
    timeout_s: 10            # default 10
    max_latency_ms: 1500     # optional latency budget
    expect_keyword: "ok"     # optional substring the body must contain
    json_path: status.db     # optional dotted path into a JSON body
    expect_value: "up"       # optional expected value at json_path
                             # (omit to assert only that the path exists)

alerts:                      # optional; console output is always on
  smtp:
    host: smtp.example.com
    port: 587                # 587 = STARTTLS, 465 = implicit TLS
    from: watchtower@example.com
    to: oncall@example.com
    user_env: SMTP_USER      # env var names, not the secrets themselves
    password_env: SMTP_PASSWORD
  twilio:
    from_number: "+15551230000"
    to_number: "+15559870000"
```

Environment variables:

| Variable | Required | Used for |
|---|---|---|
| `ANTHROPIC_API_KEY` | For AI analysis | Claude incident analysis (rule-based fallback without it) |
| `SMTP_USER` / `SMTP_PASSWORD` | If `alerts.smtp` is set | SMTP login (names configurable via `user_env` / `password_env`) |
| `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` | If `alerts.twilio` is set | Twilio API authentication |

## Alert channels

**Console**: always active. Prints the full assessment; also what `simulate` uses.

**Email (SMTP)**: enable by adding the `alerts.smtp` block. Uses the standard library (`smtplib` + `email.message`); STARTTLS on port 587, implicit TLS on 465. Credentials are read at send time from the environment variables named in the config, so the same config file can be committed safely. Works with any SMTP relay (Gmail app passwords, SES SMTP, Mailgun). On ports other than 465 the server must support STARTTLS.

**SMS (Twilio)**: enable by adding the `alerts.twilio` block and installing the optional dependency:

```bash
pip install twilio
```

The `twilio` package is intentionally not in `requirements.txt`; it is imported lazily only when an SMS is actually sent, so the rest of the tool runs without it. The message body is severity, title and summary, cut off at 480 characters, so it can be billed as more than one SMS segment.

SMTP and Twilio delivery errors are logged and do not stop the monitoring loop. If Twilio is configured but the `twilio` package is not installed, sending the first SMS raises an error and stops the run.

## Architecture

```mermaid
flowchart LR
    Y[YAML config] --> C[checks.py<br/>run HTTP checks]
    C --> R[CheckResult]
    R --> S[(store.py<br/>SQLite history)]
    S --> T{state change?<br/>ok->fail / fail->ok}
    T -- no --> Z[record only]
    T -- yes --> E[analyze.py<br/>evidence bundle]
    S -- recent history --> E
    E --> A[Claude<br/>messages.parse]
    A -- ok --> I[IncidentAssessment]
    A -- API failure --> F[rule-based fallback]
    F --> I
    I --> N1[Console]
    I --> N2[SMTP email]
    I --> N3[Twilio SMS]
```

## Project structure

```
watchtower-agent/
├── watchtower/
│   ├── __init__.py        # package metadata and public exports
│   ├── __main__.py        # enables `python -m watchtower`
│   ├── models.py          # CheckConfig, CheckResult, IncidentAssessment
│   ├── config.py          # YAML loading + validation
│   ├── checks.py          # HTTP check execution (never raises)
│   ├── store.py           # SQLite history + state-change queries
│   ├── analyze.py         # evidence bundle, Claude call, rule-based fallback
│   ├── alerts.py          # Notifier protocol: console / SMTP / Twilio
│   └── cli.py             # check / watch / report / simulate subcommands
├── examples/
│   ├── checks.example.yaml
│   └── simulated_outage.json
├── requirements.txt
├── .env.example
└── LICENSE
```

## License

MIT. See [LICENSE](LICENSE). Copyright (c) 2026 Jafar Banar.
