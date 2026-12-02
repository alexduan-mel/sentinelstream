# SentinelStream

SentinelStream is a personal research assistant for a long-horizon US stock investor. It watches SEC EDGAR for new filings from the companies on a watchlist and flags the material ones. It explains each filing from the filing itself, with numbers taken from XBRL rather than from a model. It shows what has historically followed similar events, and it keeps a decision ledger measured against QQQ. It is a single-user tool that runs as a small, monitored production system on AWS: every merge to `main` is tested, built and deployed automatically, the infrastructure is defined in Terraform, and no credentials are stored in the repo or in CI. It makes no trades and gives no buy or sell recommendations. The full spec is in [`docs/PRD.md`](docs/PRD.md), and finance and project terms are explained in plain words in the [glossary](docs/glossary.md).

![Alerts page: high filings by default, grouped under day headings, with a chip per company, a plain description of each filing, and its materiality and Slack status in one cell](docs/screenshots/alerts.png)

<details>
<summary>More screenshots: an alert's detail, Watchlist, a ticker page, Tasks, a run expanded, and Sign in</summary>

![Alert detail beside a narrowed list: what the filing says and who filed it, its Form 4 transactions, then what followed similar filings; timings and identifiers fold into a Filing record below](docs/screenshots/alert-detail.png)

![Watchlist: tracked tickers with filer type, CIK, onboarding status and last filing, then the benchmarks](docs/screenshots/watchlist.png)

![Ticker page for NVDA: eight quarters of key financials from XBRL, each number linking to its filing, then the risk-factor changes between the last two 10-Ks with Claude's cited summary](docs/screenshots/ticker.png)

![Tasks page: task definitions and run history](docs/screenshots/tasks.png)

![A run expanded: trace ID, per-issuer meta and Run again](docs/screenshots/tasks-expanded.png)

![Sign in](docs/screenshots/signin.png)

</details>

Screenshots are from the live EC2 deployment at 1440 px, with times in ET (the page can also show the viewer's own time zone). The Journal is left out on purpose: it holds the owner's own decisions and positions.

## Architecture

Stage 1 runs everything on one EC2 instance with Docker Compose, which keeps cost within the US$30-a-month target. There is no NAT gateway, no load balancer, and no inbound port. The UI is reached through an SSM port forward.

```mermaid
flowchart LR
  dev([Developer]) -->|push / merge| gh[GitHub Actions<br/>CI: pytest, Vitest, Ruff, Black,<br/>ESLint, gitleaks, Terraform]
  gh -->|OIDC, no stored keys| iam[IAM deploy role]
  gh -->|image tagged by commit SHA| ecr[(ECR)]
  gh -->|SSM Run Command: deploy.sh| ec2

  subgraph ec2[EC2 t4g.small · Docker Compose]
    api[api<br/>FastAPI + built React UI]
    sched[scheduler<br/>enqueues due runs]
    alertw[alert-worker<br/>SEC poll and daily digest]
    worker[worker<br/>other ingestion, onboarding]
    research[research-worker<br/>base-rate calculations]
    pg[(Postgres 16<br/>on EBS volume)]
    api --> pg
    sched --> pg
    alertw --> pg
    worker --> pg
    research --> pg
  end

  ecr -->|pull| ec2
  ssm[(SSM Parameter Store<br/>secrets)] -->|env at deploy time| ec2
  ec2 -->|container logs| cw[CloudWatch Logs<br/>+ task_run_failed alarm]
  alertw -->|shared rate limit, Retry-After| sec[SEC EDGAR<br/>filings, Form 4 XML, XBRL]
  worker -->|shared rate limit| sec
  worker --> massive[Massive<br/>daily bars, market-wide bars,<br/>splits, ticker details]
  alertw -->|high filings once each,<br/>daily digest| slack[Slack webhook]
  api -->|check a ticker before adding it| sec
  you([Investor]) -->|SSM port forward| api
```

- **All background work goes through `task_runs`** ([ADR 0003](docs/decisions/0003-scheduler-and-worker.md)). The scheduler only enqueues. Each worker serves one queue: `alert-worker` runs only the SEC poll and the daily digest, so a poll never waits behind a long backfill on `worker` ([ADR 0019](docs/decisions/0019-alert-worker-and-shared-rate-limits.md)), and `research-worker` runs long calculations. A worker claims runs with `FOR UPDATE SKIP LOCKED` and holds a per-task advisory lock, so an overlapping run ends `skipped`. The "Run now" button and the CLI insert the same `pending` rows, and the API answers 202.
- **Every fact row carries `known_at`,** the time it became public: EDGAR acceptance for filings, the 16:00 ET close for daily bars. Writes upsert on stable business keys, so every job is safe to rerun ([ADR 0002](docs/decisions/0002-baseline-data-model.md), [ADR 0004](docs/decisions/0004-sec-filings-ingestion.md), [ADR 0006](docs/decisions/0006-edgar-acceptance-time-is-utc.md)). Research code reads facts only through one as-of reader, which returns rows with `known_at` strictly before the study's date; tests prove it never looks ahead ([ADR 0011](docs/decisions/0011-as-of-data-access.md)).
- **Market-wide prices for research** ([ADR 0012](docs/decisions/0012-market-wide-daily-bars.md)). One request per trading day loads every US stock's daily bar, as traded rather than split-adjusted, including stocks that later delist. Two years are backfilled a few days per run, oldest first, so the worker never holds up the 5-minute SEC poll. A daily check at 08:00 New York time fails loudly if any trading day is missing, or looks partial, so the history keeps growing past the plan's two years.
- **Splits are data, not guesses** ([ADR 0013](docs/decisions/0013-stock-splits.md)). A daily job loads every US stock split. Research uses them to compare as-traded prices across a split, and when a watchlist ticker splits, the job queues a re-fetch of its split-adjusted history.
- **Insider trades market-wide, from SEC's own datasets** ([ADR 0014](docs/decisions/0014-insider-transactions-data-sets.md)). Every Form 3, 4 and 5 transaction from the last two years comes from SEC's quarterly Insider Transactions Data Sets, a few quarters per run. Each counts as public from the end of its filing date, since the datasets carry no acceptance time.
- **Base rates are averages over history, not predictions** ([ADR 0015](docs/decisions/0015-base-rate-calculator.md)). For every past event of a kind (so far, insider open-market purchases), the calculator buys at the first close after the event became public, sells 1, 5, 20 and 60 sessions later, takes off trading costs (0.10% a trade, or half the stock's estimated spread if wider), and compares with QQQ, showing SPY too. It reports sample size, average, median, the share that beat QQQ and a 95% range, with and without the $5 and $1M-a-day filters. It covers 8-K items too ([ADR 0017](docs/decisions/0017-market-wide-8k-history.md)): every 8-K filed in the last two years, found through EDGAR's quarterly index, with its items and acceptance time read from each company's submissions record. A daily run stores a base rate for every kind of high alert, by industry and for the whole market, and an alert shows its industry's when that has at least 30 past events, otherwise the market's, on the Alert detail page and as one line in Slack ([ADR 0018](docs/decisions/0018-alert-base-rates.md)). It runs on its own `research-worker`, so it never holds up the SEC poll ([ADR 0016](docs/decisions/0016-research-worker.md)).
- **Key financials come straight from XBRL** ([ADR 0020](docs/decisions/0020-xbrl-key-financials.md)). Nine line items per quarter and fiscal year, each mapped from whichever tag the company used (Alphabet changed its revenue tag in 2025). A quarter that was not filed on its own is worked out from longer periods, for example Q4 = full year − first nine months, and is never estimated. Every value lists the filed facts it came from, with EDGAR links.
- **Data providers are treated politely.** SEC requests carry a declared User-Agent. Each provider's rate limit is one token bucket in Postgres that every process (api and workers) takes from before every request, so together they stay well under SEC's 10 requests a second and Massive's 5 a minute; a `Retry-After` or backoff in one process holds off all of them ([ADR 0019](docs/decisions/0019-alert-worker-and-shared-rate-limits.md)). Every HTTP call retries with exponential backoff. A missing credential fails the run with a clear error instead of falling back to placeholder data.
- **Alerts are decided by plain rules, per company** ([ADR 0007](docs/decisions/0007-filing-issuer-links.md), [ADR 0008](docs/decisions/0008-materiality-rules-v0.md)). A filing is linked to every watchlist company EDGAR lists it under. It is high for a company when it is an 8-K with item 1.01, 2.02, 4.02 or 5.02 from a domestic filer, or a Form 4 open-market purchase of that company's shares, read from the Form 4 XML. Everything else is low and only shown in the UI.
- **Every filing says what it is, in plain words.** The Alerts list opens on high filings, the ones that are or would be pushed, with low ones a click away. An 8-K shows its items with SEC's titles; a Form 4 shows its trades by kind and who filed it, from the Form 4 XML; every other form gets a short description of what it is for, so a Form 144 reads "Notice of a planned sale of restricted or control shares" rather than a bare number. Opening a filing puts what it says and what followed similar filings first, and folds the timings and identifiers into a record below.
- **Each high filing reaches Slack once** ([ADR 0009](docs/decisions/0009-slack-notifier.md)). An outbox keyed on accession number and channel deduplicates. History and stale filings are never pushed. Delivery happens in the same 5-minute poll that found the filing, and each alert records how long it took from EDGAR acceptance.
- **Tickers are onboarded, not hand-seeded** ([ADR 0010](docs/decisions/0010-ticker-onboarding.md)). A symbol is checked with SEC before it is added, so the watchlist only holds real companies. A job then ties it to its SEC issuer, cross-checks it with the price provider, and loads two years of filings, daily prices (from the listing date, since a ticker can be reused) and XBRL facts, moving it from pending to backfilling to ready.
- **Failures page someone.** Every failed run writes one `task_run_failed` log line, which a CloudWatch alarm turns into an email.
- **Sign-in** uses PBKDF2 password hashes, an HMAC-signed HttpOnly cookie, and a login lockout. Every `/api` route except login and logout requires a session ([ADR 0005](docs/decisions/0005-session-auth.md)).

Other decisions are recorded in [`docs/decisions/`](docs/decisions).

## Scope and roadmap

| Milestone | Status | What it delivers |
| --- | --- | --- |
| **M0** Showcase repo on AWS | Done, Nov 2026 | CI with gitleaks, Terraform for stage 1, auto-deploy to EC2 on merge, scheduler and worker, SEC filings and daily price ingestion, sign-in, the Tasks page, and a read-only Alerts list of stored filings |
| **M1** Alerts live | Built; waiting on a live 8-K | Materiality rules v0 (8-K items 1.01, 2.02, 4.02, 5.02 and Form 4 open-market purchases), Slack alerts deduplicated by accession number, ticker onboarding with the Watchlist page, materiality and Slack delivery on the Alerts page, an Alert detail page with acceptance-to-Slack timing, and the `task_run_failed` alarm. The last check, a real watchlist 8-K reaching Slack within 10 minutes of EDGAR acceptance, waits for one to be filed |
| **M2** Evidence harness | Done, Nov 2026 | As-of data access with tests proving lookahead is blocked, event studies with costs, a base rate (with sample size) on every high alert, and the insider-buying study |
| **M3** Explain | Done, Nov 2026 | XBRL fundamentals and a year-over-year 10-K diff with citations to filing sections |
| **M4** Journal | Done, Nov 2026 | Decision ledger, and returns against QQQ split into alpha and beta |
| Docs and polish | Done, 1 Dec 2026 | README brought up to date; UI and interaction polish, including the Alerts redesign (high filings by default, company chips, day headings, a plain description on every row, Materiality and Slack in one cell, and the alert detail reordered) |
| **M5** Events, news and digest | In progress, 1 Dec 2026 – 10 Jan 2027 | One `events` table for filings and news with `known_at`, raw payloads kept in S3, a daily Slack digest, news with cross-source dedupe and versioned rules-based sentiment, and a base rate for large companies |
| **M6** Ask about this page | Planned, 11 – 17 Jan 2027 | A side panel that answers questions about the page on screen from the same data the page shows, behind sign-in, with its own API key and a daily quota |
| AWS stage 2 | Optional | RDS, ECS Fargate, S3 and CloudFront |

**Out of scope:** trade execution and broker connections; buy or sell recommendations; options, intraday data and order books; charting, screeners and a general fundamentals UI; and multi-user SaaS. Broker apps and TradingView already cover those well.

**Watchlist:** NVDA, SPCX (SpaceX), ANT (Anthropic), GOOGL, AMZN and NBIS (Nebius, a foreign private issuer that files 20-F and 6-K, though its insiders file Form 4), with QQQ as the benchmark and SPY for reference. More tickers are added on the Watchlist page.

## Run locally

Requires Docker, [uv](https://docs.astral.sh/uv/) and Node 22.

```sh
cp .env.example .env             # then set AUTH_SESSION_SECRET and AUTH_ADMIN_PASSWORD
docker compose up --build        # Postgres 16, then api (web UI on http://127.0.0.1:8000), scheduler, alert-worker, worker and research-worker
curl http://127.0.0.1:8000/healthz
```

Open http://127.0.0.1:8000 and sign in as `admin` with `AUTH_ADMIN_PASSWORD`. The first login stores a hash of that password. Ingestion runs need `SEC_USER_AGENT` (an application name and a contact email, as SEC requires) and `MASSIVE_API_KEY`. Without them a run fails with a clear configuration error. High alerts go to Slack through `SLACK_WEBHOOK_URL`; while it is empty, a poll with an alert to send ends `partial` and the alert waits. On EC2 all of these settings come from Parameter Store, and they are read at deploy time.

Background work goes through `task_runs` ([ADR 0003](docs/decisions/0003-scheduler-and-worker.md)): the `scheduler` enqueues due tasks as pending runs, and the worker serving each task's queue claims and executes them: `alert-worker` for the SEC poll and the digest, `research-worker` for base rates and 10-K text work, `worker` for the rest. Adding a ticker (`POST /api/instruments`) queues `onboard_tickers`, which ties it to its SEC issuer and loads two years of filings, daily prices and XBRL facts before marking it ready ([ADR 0010](docs/decisions/0010-ticker-onboarding.md)). After that, `refresh_xbrl_facts` loads the XBRL facts of each new 10-Q, 10-K or 20-F within the hour ([ADR 0021](docs/decisions/0021-xbrl-refresh.md)). `extract_10k_sections` reads risk factors (Item 1A) and MD&A (Item 7) from each company's two latest 10-Ks as numbered paragraphs ([ADR 0022](docs/decisions/0022-10k-sections.md)). `diff_10k_sections` then finds the paragraphs added, removed and changed since the year before ([ADR 0023](docs/decisions/0023-10k-year-over-year-diff.md)). `summarize_10k_changes` has Claude write a few points on the most significant changes, each citing the changes it rests on; points without a valid citation are rejected ([ADR 0024](docs/decisions/0024-10k-change-summaries.md)). It needs `ANTHROPIC_API_KEY`. The jobs keep each response they parse, unchanged, and `archive_raw_payloads` moves those copies to the S3 data bucket every hour, one object per source, kind and hour; it needs `DATA_BUCKET` ([ADR 0030](docs/decisions/0030-raw-payload-layer.md)). At 17:30 New York time every day, `send_daily_digest` posts one Slack message to the alerts channel: the watchlist's high filings, the 8-K items 7.01 and 8.01 that were not pushed, a count of everything else, the news judged High (and whether each was sent) or Medium, a count of other news per company, and how the SEC and news polls ran. It is sent even on a quiet day, so silence in the channel means something stopped ([ADR 0031](docs/decisions/0031-daily-digest.md)). Every 5 minutes, `ingest_news` fetches the watchlist's news from Finnhub, groups copies of one article into a story, and links each story to the watchlist companies its headline or summary names, with a confidence; it needs `FINNHUB_API_KEY` ([ADR 0032](docs/decisions/0032-news.md)). In the same run, Claude Haiku judges how important each new story about a company is, with a reason and a quote that must appear in the story; when it can't (no `ANTHROPIC_API_KEY`, an error, or `NEWS_SCORING_DAILY_LIMIT` calls already made today, 500 by default), keyword rules judge it instead. Stories judged High go to Slack, starting "News ·", at most 3 per company a New York day, while the **Slack news alerts** switch on the News view is on; filing alerts never read the switch. `backfill_news` loads a year of each watchlist company's news as history, one company and day per request, oldest first, and does the same for a company added later. `score_news_sentiment` gives every story a rules-based sentiment carried over from the prototype (positive, neutral or negative, with the words that matched), versioned so a new rule set recomputes them all ([ADR 0033](docs/decisions/0033-news-sentiment.md)). Queue a run with **Run now** on the Tasks page, or from the command line:

```sh
docker compose exec worker python -m orchestration.enqueue ingest_sec_filings   # prints the run id
docker compose logs -f alert-worker   # the poll runs here; other tasks log in worker or research-worker
```

The Journal records the owner's own decisions (Opened, Added, Trimmed, Closed or Pass) with a thesis, optionally the alert it came from, and for a real trade its day, price and shares. It is an append-only ledger: the time comes from the server, a trade price is checked against that day's range, and an entry is never edited, only corrected or withdrawn by a later row (`GET`/`POST /api/journal`, `POST /api/journal/{id}/corrections`; [ADR 0025](docs/decisions/0025-journal-ledger.md)). Log one from the Journal tab, or with "Log a decision" on an alert's page. Each entry is scored from its trade price, or the first close after it was logged, against QQQ and SPY over the same days, worked out from stored prices on each request ([ADR 0026](docs/decisions/0026-journal-scores.md)). Its return is split into the part QQQ's moves explain (beta times QQQ's return) and the rest, alpha, from a regression of its daily returns once it has 20 of them ([ADR 0027](docs/decisions/0027-journal-alpha-beta.md)). The Journal page shows each entry's return, vs QQQ, alpha, beta and whether the call was right, a record of all calls together, and a "my money" view of the positions logged with share counts against the same dollars in QQQ ([ADR 0028](docs/decisions/0028-journal-money-view.md)).

Every app container applies pending SQL migrations from [`infra/migrations`](infra/migrations) before it starts, under a Postgres advisory lock ([ADR 0002](docs/decisions/0002-baseline-data-model.md)). To run them by hand: `uv run python -m orchestration.migrations` with the `POSTGRES_*` settings exported.

Development without Docker:

```sh
uv sync                          # Python 3.11 env with dev tools
uv run uvicorn api.app:app --reload
(cd web && npm ci && npm run dev) # Vite on :5173, proxies the API
```

## Checks

The database tests (migrations, task runs, scheduler, worker, API) need a disposable Postgres; without `TEST_DATABASE_URL` they are skipped locally (CI always runs them).

```sh
docker run --rm -d --name ss-test-pg -p 127.0.0.1:55432:5432 -e POSTGRES_PASSWORD=test postgres:16
export TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/postgres
uv run pytest && uv run ruff check . && uv run black --check .
(cd web && npm test && npm run lint && npm run format:check)
uvx pre-commit install           # gitleaks, Ruff and Black on every commit
```

## Deploy

Every push to `main` that passes CI deploys automatically ([`deploy.yml`](.github/workflows/deploy.yml)):

1. Build the arm64 image natively and push it to ECR, tagged with the full commit SHA.
2. Send [`infra/deploy/deploy.sh`](infra/deploy/deploy.sh) and the Compose files to the EC2 host with SSM Run Command.
3. On the host: load secrets from SSM Parameter Store into a tmpfs env file, check the EBS data volume is mounted, run `docker compose up --wait` (each app container applies pending migrations as it starts, and every app service must report healthy), and require `/healthz` to report the new SHA. If it doesn't, the previous image is started again.

AWS access is OIDC only, with no stored keys. To roll back, run the **Deploy** workflow by hand with an older commit SHA. Its image is still in ECR, so nothing is rebuilt.

```sh
gh workflow run deploy.yml --ref main -f image_tag=<full-commit-sha>
```

Infrastructure, and how to reach the host and the UI over SSM, is in [`infra/terraform`](infra/terraform/README.md).

## Layout

| Path | Purpose |
| --- | --- |
| `ingestion/` | Providers (SEC, Massive), normalisers, the SEC poller, price bars, ticker onboarding |
| `orchestration/` | Scheduler, task runs, locks, dispatch, migrations |
| `alerts/` | Materiality rules, classification, the Slack notifier and its outbox |
| `filings/` | 8-K item titles, Form 4 XML, XBRL company facts and the key-financials mapping, EDGAR links |
| `research/` | Point-in-time (as-of) data access, the base-rate calculator and the insider-buying study (M2; write-up in `docs/research/`) |
| `ledger/` | Decision ledger (M4) |
| `api/` | FastAPI app; also serves the built web UI |
| `web/` | React + TypeScript frontend |
| `infra/` | Terraform, Compose files, SQL migrations |
| `docs/` | PRD, decision records, screenshots |
