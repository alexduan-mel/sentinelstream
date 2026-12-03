# Development

## Run locally

Requires Docker, [uv](https://docs.astral.sh/uv/) and Node 22.

```sh
cp .env.example .env             # then set AUTH_SESSION_SECRET and AUTH_ADMIN_PASSWORD
docker compose up --build        # Postgres 16, then api (web UI on http://127.0.0.1:8000), scheduler, alert-worker, worker and research-worker
curl http://127.0.0.1:8000/healthz
```

Open http://127.0.0.1:8000 and sign in as `admin` with `AUTH_ADMIN_PASSWORD`. The first login stores a hash of that password.

Development without Docker:

```sh
uv sync                          # Python 3.11 env with dev tools
uv run uvicorn api.app:app --reload
(cd web && npm ci && npm run dev) # Vite on :5173, proxies the API
```

## Settings

Every setting is listed, with placeholder values and comments, in [`.env.example`](../.env.example). On EC2 they all come from SSM Parameter Store and are read at deploy time. A task that needs a missing credential fails with a clear configuration error rather than using placeholder data; [tasks.md](tasks.md) shows which task needs which.

| Setting | Needed for |
| --- | --- |
| `AUTH_SESSION_SECRET`, `AUTH_ADMIN_PASSWORD` | Sign-in ([ADR 0005](decisions/0005-session-auth.md)) |
| `SEC_USER_AGENT` | Every SEC request: an application name and a contact email, as SEC requires |
| `MASSIVE_API_KEY` | Daily bars, market-wide bars, splits, onboarding |
| `FINNHUB_API_KEY` | News poll and news backfill |
| `SLACK_WEBHOOK_URL` | Filing and news alerts, the daily digest. While empty, a poll with an alert to send ends `partial` and the alert waits |
| `ANTHROPIC_API_KEY` | 10-K change summaries; news importance (keyword rules judge news without it) |
| `NEWS_SCORING_DAILY_LIMIT` | Most Claude calls a New York day for news importance; 500 by default |
| `DATA_BUCKET` | Hourly archive of raw payloads to S3 |
| `POSTGRES_*` | Database connection; Compose sets them for local use |

## Migrations

Every app container applies pending SQL migrations from [`infra/migrations`](../infra/migrations) before it starts, under a Postgres advisory lock ([ADR 0002](decisions/0002-baseline-data-model.md)). To run them by hand: `uv run python -m orchestration.migrations` with the `POSTGRES_*` settings exported.

## Checks

The database tests (migrations, task runs, scheduler, worker, API) need a disposable Postgres; without `TEST_DATABASE_URL` they are skipped locally (CI always runs them).

```sh
docker run --rm -d --name ss-test-pg -p 127.0.0.1:55432:5432 -e POSTGRES_PASSWORD=test postgres:16
export TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/postgres
uv run pytest && uv run ruff check . && uv run black --check .
(cd web && npm test && npm run lint && npm run format:check)
uvx pre-commit install           # gitleaks, Ruff and Black on every commit
```

Before UI work, read [`web/DESIGN.md`](../web/DESIGN.md).
