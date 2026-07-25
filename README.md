# watchtower-agent

Uptime monitoring that sends you a text message explaining what broke — not a wall of raw metrics.

## The problem

Small teams don't lack monitoring data; they lack someone to read it at 3 a.m. A typical uptime tool fires "HTTP 503 on /health, assertion failed" and leaves the on-call person to reconstruct what that means, how bad it is, and what to do first. The interpretation step — the part that actually takes a human minutes under stress — is exactly the part most tools skip.

watchtower-agent closes that gap. Deterministic code decides *when* something is wrong; Claude writes the *story*: what failed, the likely cause given the evidence, and the first things worth trying. The result arrives on your console, inbox, or phone as a few readable sentences.

## What it does

- **Runs health checks from a YAML config** — status code, latency budget, keyword-in-body, and JSON field assertions (dotted paths like `status.db`) against any HTTP endpoint.
- **Stores history in SQLite** (stdlib, zero setup) and detects state changes: `ok → fail` opens an incident, `fail → ok` closes it. No alert spam while something stays broken.
- **Analyzes each incident with Claude** in a single structured-output API call: severity classification (`info` / `degraded` / `outage`), a plain-English summary, a probable cause grounded in the evidence (current failure, recent history, check config), and suggested next steps.
- **Delivers through pluggable channels** — console always, SMTP email and Twilio SMS optionally.
- **Falls back to rule-based analysis** whenever the Claude API is unavailable, so alerts always go out.
- **Ships a simulator** so you can watch the whole incident pipeline run without breaking anything real.

Here is an alert as it appears on the console (the SMS carries the first two lines plus the summary):

```
========================================================================
  WATCHTOWER ALERT  [OUTAGE]  checkout-api is returning 503s under rising load
========================================================================
  Check:    checkout-api
  Time:     2026-07-24T09:04:00+00:00
  Status:   503   Latency: 8034ms

  checkout-api went from healthy to failing three checks in a row with
  HTTP 503. Latency climbed from ~90ms to over 8 seconds across those
  failures before the errors began, which points to the service being
  overwhelmed rather than fully offline.

  Probable cause: The backend is saturated or a dependency behind it is
  timing out — the rising latency preceding the 503s is the classic
  pattern of a service exhausting its worker pool.
  Suggested actions:
    1. Check the checkout service's CPU, memory, and connection-pool
       metrics for saturation around 09:02 UTC.
    2. Look for a deploy, traffic spike, or slow database query that
       started in the minutes before the first failure.
    3. If a recent deploy lines up, roll it back; otherwise scale the
       service or its bottlenecked dependency.
========================================================================
```

## Design decisions

- **The LLM writes the story; deterministic code decides when to alert.** State-change detection, scheduling, and delivery never involve a model. Claude only turns an already-confirmed incident into something a human can act on. Hallucination risk is contained to prose quality, never to whether you get paged.
- **Monitoring never depends on the LLM being up.** Every Claude call is wrapped: rate limits, connection failures, API errors, and missing credentials all degrade to a rule-based assessment built from the same evidence. The alert is less insightful but always delivered.
- **One API call per incident.** Severity and narrative come from a single `messages.parse` call with a Pydantic schema — no second round trip, no JSON glue code.
- **Secrets stay in the environment.** The YAML config names *which* env vars hold SMTP credentials; Twilio and Anthropic keys are read from their standard env vars. Nothing sensitive is ever written to the config or the database.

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

The simulator uses an in-memory database and the console notifier only, so it is safe to run anywhere. Without an `ANTHROPIC_API_KEY` everything still works — you will see the rule-based fallback instead of the AI analysis.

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

**Console** — always active. Prints the full assessment; also what `simulate` uses.

**Email (SMTP)** — enable by adding the `alerts.smtp` block. Uses the standard library (`smtplib` + `email.message`); STARTTLS on port 587, implicit TLS on 465. Credentials are read at send time from the environment variables named in the config, so the same config file can be committed safely. Works with any SMTP relay (Gmail app passwords, SES SMTP, Mailgun, a local relay with no auth).

**SMS (Twilio)** — enable by adding the `alerts.twilio` block and installing the optional dependency:

```bash
pip install twilio
```

The `twilio` package is intentionally not in `requirements.txt`; it is imported lazily only when an SMS is actually sent, so the rest of the tool runs without it. Messages are trimmed (title + severity + summary) to fit a single text.

A failing alert channel is logged and never crashes the monitoring loop.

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

MIT — see [LICENSE](LICENSE). Copyright (c) 2026 Jafar Banar.
