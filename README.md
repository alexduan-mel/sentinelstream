# SentinelStream

[![CI](https://github.com/alexduan-mel/sentinelstream/actions/workflows/ci.yml/badge.svg)](https://github.com/alexduan-mel/sentinelstream/actions/workflows/ci.yml)
[![Deploy](https://github.com/alexduan-mel/sentinelstream/actions/workflows/deploy.yml/badge.svg)](https://github.com/alexduan-mel/sentinelstream/actions/workflows/deploy.yml)

**A research assistant for a long-horizon US stock investor.** It watches SEC filings and news for a watchlist, flags the material ones, explains them from the filings themselves, and shows what has historically followed similar events.

It runs as a small, monitored production system on AWS: every merge to `main` is tested and deployed automatically, the infrastructure is in Terraform, and no credentials live in the repo or in CI. It makes no trades and gives no buy or sell recommendations.

![Alerts page: high filings by default, grouped under day headings, with a chip per company, a plain description of each filing, and its materiality and Slack status in one cell](docs/screenshots/alerts.png)

<table>
<tr>
<td width="33%"><img src="docs/screenshots/alert-detail.png" alt="Alert detail: what the filing says, its Form 4 transactions, then what followed similar filings"><br><sub><b>Alert detail</b>: the filing, then what followed similar ones</sub></td>
<td width="33%"><img src="docs/screenshots/ticker.png" alt="Ticker page for NVDA: key financials from XBRL and Claude's cited summary of 10-K risk-factor changes"><br><sub><b>Ticker</b>: XBRL financials and cited 10-K changes</sub></td>
<td width="33%"><img src="docs/screenshots/watchlist.png" alt="Watchlist: tracked tickers with filer type, CIK, onboarding status and last filing"><br><sub><b>Watchlist</b>: onboarding status per ticker</sub></td>
</tr>
</table>

More in the [screenshot gallery](docs/screenshots.md).

## What it does

| Module | What it gives you |
| --- | --- |
| **Alert** | Material 8-Ks (items 1.01, 2.02, 4.02, 5.02), insider open-market buys and important news, pushed to Slack once, plus a daily digest |
| **Explain** | Key financials straight from XBRL, and a year-over-year 10-K diff with Claude's summary, where every point cites its source |
| **Evidence** | Base rates for each kind of alert: what stocks did 1–60 sessions after similar events, after costs and against QQQ, from point-in-time data |
| **Journal** | A decision ledger scored against QQQ, with returns split into alpha and beta ([details](docs/journal.md)) |

## How it is built

```mermaid
flowchart LR
  sec[SEC EDGAR] --> workers
  massive[Massive prices] --> workers
  finnhub[Finnhub news] --> workers

  subgraph ec2[One EC2 instance · Docker Compose]
    sched[scheduler] --> pg
    workers[alert, default and<br/>research workers] --> pg[(Postgres)]
    api[FastAPI + React UI] --> pg
  end

  workers -->|cited summaries,<br/>news importance| claude[Claude API]
  workers -->|raw payloads| s3[(S3)]
  workers -->|alerts, digest| slack[Slack]
  you([Investor]) -->|SSM port forward| api
```

- **Point-in-time by construction.** Every fact row carries `known_at`, the moment it became public, and research reads only through an as-of layer that tests prove never looks ahead.
- **Numbers come from data, not models.** Financials are from XBRL; model output is rejected unless it cites the filing section or story it rests on.
- **One queue per kind of work.** The SEC and news polls run on their own worker, so a long backfill never delays an alert; overlapping runs are skipped under advisory locks.
- **Polite to data providers.** Rate limits are token buckets in Postgres shared by every process, with backoff and `Retry-After` honoured across all of them.
- **No stored credentials.** CI reaches AWS through OIDC, secrets come from SSM Parameter Store, and gitleaks runs in CI and on every commit.
- **Recorded decisions.** 34 architecture decision records in [`docs/decisions/`](docs/decisions).

The full design, with the deployment diagram, is in [docs/architecture.md](docs/architecture.md).

## Status

M0–M4 are done, M5 (events, news and a daily digest) is in progress, and M6 (ask questions about the page on screen) is planned for January 2027. See the [roadmap](docs/roadmap.md).

## Quick start

Requires Docker, [uv](https://docs.astral.sh/uv/) and Node 22.

```sh
cp .env.example .env             # then set AUTH_SESSION_SECRET and AUTH_ADMIN_PASSWORD
docker compose up --build        # web UI on http://127.0.0.1:8000, sign in as admin
```

Ingestion needs provider keys; see [development.md](docs/development.md) for settings, tests and running without Docker.

## Documentation

| Doc | Contents |
| --- | --- |
| [PRD](docs/PRD.md) | Product spec, goals and milestone plans |
| [Architecture](docs/architecture.md) | Deployment diagram, design decisions, code layout |
| [Background tasks](docs/tasks.md) | Every scheduled task, its queue, schedule and settings |
| [Development](docs/development.md) | Running locally, settings, migrations, checks |
| [Deployment](docs/deployment.md) | CI/CD, rollback, infrastructure |
| [Roadmap](docs/roadmap.md) | Milestone status, scope, watchlist |
| [Research](docs/research/insider-buying.md) | The insider-buying study |
| [Glossary](docs/glossary.md) | Finance and project terms in plain words |
