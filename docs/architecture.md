# Architecture

Stage 1 runs everything on one EC2 instance with Docker Compose, which keeps cost within the US$30-a-month target. There is no NAT gateway, no load balancer, and no inbound port. The UI is reached through an SSM port forward ([ADR 0001](decisions/0001-stage1-single-ec2.md)).

```mermaid
flowchart LR
  dev([Developer]) -->|push / merge| gh[GitHub Actions<br/>CI: pytest, Vitest, Ruff, Black,<br/>ESLint, gitleaks, Terraform]
  gh -->|OIDC, no stored keys| iam[IAM deploy role]
  gh -->|image tagged by commit SHA| ecr[(ECR)]
  gh -->|SSM Run Command: deploy.sh| ec2

  subgraph ec2[EC2 t4g.small · Docker Compose]
    api[api<br/>FastAPI + built React UI]
    sched[scheduler<br/>enqueues due runs]
    alertw[alert-worker<br/>SEC poll, news poll, daily digest]
    worker[worker<br/>other ingestion, onboarding,<br/>backfills, raw archive]
    research[research-worker<br/>base rates, 10-K diffs and summaries,<br/>news sentiment]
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
  alertw -->|shared rate limit| finnhub[Finnhub<br/>company news]
  worker -->|news backfill| finnhub
  alertw -->|news importance| claude[Claude API]
  research -->|cited 10-K summaries| claude
  worker -->|raw payloads, hourly| s3[(S3 data bucket)]
  alertw -->|high filings and news,<br/>daily digest| slack[Slack webhook]
  api -->|check a ticker before adding it| sec
  you([Investor]) -->|SSM port forward| api
```

## Design decisions

- **All background work goes through `task_runs`** ([ADR 0003](decisions/0003-scheduler-and-worker.md)). The scheduler only enqueues. Each worker serves one queue: `alert-worker` runs the SEC poll, the news poll and the daily digest, so they never wait behind a long backfill on `worker` ([ADR 0019](decisions/0019-alert-worker-and-shared-rate-limits.md), amended by [ADR 0032](decisions/0032-news.md)), and `research-worker` runs long calculations ([ADR 0016](decisions/0016-research-worker.md)). A worker claims runs with `FOR UPDATE SKIP LOCKED` and holds a per-task advisory lock, so an overlapping run ends `skipped`. The "Run now" button and the CLI insert the same `pending` rows, and the API answers 202. Every task and its queue is listed in [tasks.md](tasks.md).
- **Every fact row carries `known_at`,** the time it became public: EDGAR acceptance for filings, the 16:00 ET close for daily bars, the publish time for news. Writes upsert on stable business keys, so every job is safe to rerun ([ADR 0002](decisions/0002-baseline-data-model.md), [ADR 0004](decisions/0004-sec-filings-ingestion.md), [ADR 0006](decisions/0006-edgar-acceptance-time-is-utc.md)). Research code reads facts only through one as-of reader, which returns rows with `known_at` strictly before the study's date; tests prove it never looks ahead ([ADR 0011](decisions/0011-as-of-data-access.md)).
- **One `events` index for every source** ([ADR 0029](decisions/0029-events-index.md)). A row says which item, from which source, concerns which watchlist ticker, with what link confidence, and when it became public; the item's details stay in its source table. It holds watchlist events only, so market-wide research data never floods the Events page.
- **Raw payloads are kept unchanged** ([ADR 0030](decisions/0030-raw-payload-layer.md)). Jobs keep each response they parse, and an hourly run moves those copies to S3, one object per source, kind and hour, never overwritten. Derived layers such as news sentiment can be recomputed from them.
- **Market-wide prices for research** ([ADR 0012](decisions/0012-market-wide-daily-bars.md)). One request per trading day loads every US stock's daily bar, as traded rather than split-adjusted, including stocks that later delist. Two years are backfilled a few days per run, oldest first, so the worker never holds up the 5-minute SEC poll. A daily check at 08:00 New York time fails loudly if any trading day is missing, or looks partial, so the history keeps growing past the plan's two years.
- **Splits are data, not guesses** ([ADR 0013](decisions/0013-stock-splits.md)). A daily job loads every US stock split. Research uses them to compare as-traded prices across a split, and when a watchlist ticker splits, the job queues a re-fetch of its split-adjusted history.
- **Insider trades market-wide, from SEC's own datasets** ([ADR 0014](decisions/0014-insider-transactions-data-sets.md)). Every Form 3, 4 and 5 transaction from the last two years comes from SEC's quarterly Insider Transactions Data Sets, a few quarters per run. Each counts as public from the end of its filing date, since the datasets carry no acceptance time.
- **Base rates are averages over history, not predictions** ([ADR 0015](decisions/0015-base-rate-calculator.md)). For every past event of a kind, the calculator buys at the first close after the event became public, sells 1, 5, 20 and 60 sessions later, takes off trading costs (0.10% a trade, or half the stock's estimated spread if wider), and compares with QQQ, showing SPY too. It reports sample size, average, median, the share that beat QQQ and a 95% range, with and without the $5 and $1M-a-day filters. It covers insider open-market purchases and 8-K items: every 8-K filed in the last two years, found through EDGAR's quarterly index, with its items and acceptance time read from each company's submissions record ([ADR 0017](decisions/0017-market-wide-8k-history.md)). A daily run stores a base rate for every kind of high alert, by industry and for the whole market, and an alert shows its industry's when that has at least 30 past events, otherwise the market's, on the Alert detail page and as one line in Slack ([ADR 0018](decisions/0018-alert-base-rates.md)).
- **Key financials come straight from XBRL** ([ADR 0020](decisions/0020-xbrl-key-financials.md)). Nine line items per quarter and fiscal year, each mapped from whichever tag the company used (Alphabet changed its revenue tag in 2025). A quarter that was not filed on its own is worked out from longer periods, for example Q4 = full year − first nine months, and is never estimated. Every value lists the filed facts it came from, with EDGAR links.
- **Model output must cite its source.** Claude's 10-K change summaries cite the paragraph changes they rest on, and points without a valid citation are rejected ([ADR 0024](decisions/0024-10k-change-summaries.md)). News importance comes with a reason and a quote that must appear in the story, with keyword rules as the fallback ([ADR 0032](decisions/0032-news.md)). Numbers never come from a model.
- **Data providers are treated politely.** SEC requests carry a declared User-Agent. Each provider's rate limit is one token bucket in Postgres that every process (api and workers) takes from before every request, so together they stay well under SEC's 10 requests a second, Massive's 5 a minute and Finnhub's limit; a `Retry-After` or backoff in one process holds off all of them ([ADR 0019](decisions/0019-alert-worker-and-shared-rate-limits.md)). Every HTTP call retries with exponential backoff. A missing credential fails the run with a clear error instead of falling back to placeholder data.
- **Alerts are decided by plain rules, per company** ([ADR 0007](decisions/0007-filing-issuer-links.md), [ADR 0008](decisions/0008-materiality-rules-v0.md)). A filing is linked to every watchlist company EDGAR lists it under. It is high for a company when it is an 8-K with item 1.01, 2.02, 4.02 or 5.02 from a domestic filer, or a Form 4 open-market purchase of that company's shares, read from the Form 4 XML. Everything else is low and only shown in the UI.
- **Every filing says what it is, in plain words.** The Events page's Filings tab opens on high filings, the ones that are or would be pushed, with low ones a click away. An 8-K shows its items with SEC's titles; a Form 4 shows its trades by kind and who filed it, from the Form 4 XML; every other form gets a short description of what it is for, so a Form 144 reads "Notice of a planned sale of restricted or control shares" rather than a bare number. Opening a filing puts what it says and what followed similar filings first, and folds the timings and identifiers into a record below.
- **Each high filing reaches Slack once** ([ADR 0009](decisions/0009-slack-notifier.md)). An outbox keyed on accession number and channel deduplicates. History and stale filings are never pushed. Delivery happens in the same 5-minute poll that found the filing, and each alert records how long it took from EDGAR acceptance.
- **Tickers are onboarded, not hand-seeded** ([ADR 0010](decisions/0010-ticker-onboarding.md)). A symbol is checked with SEC before it is added, so the watchlist only holds real companies. A job then ties it to its SEC issuer, cross-checks it with the price provider, and loads two years of filings, daily prices (from the listing date, since a ticker can be reused) and XBRL facts, moving it from pending to backfilling to ready.
- **Failures page someone.** Every failed run writes one `task_run_failed` log line, which a CloudWatch alarm turns into an email.
- **Sign-in** uses PBKDF2 password hashes, an HMAC-signed HttpOnly cookie, and a login lockout. Every `/api` route except login and logout requires a session ([ADR 0005](decisions/0005-session-auth.md)).

Every decision record is in [`decisions/`](decisions).

## Code layout

| Path | Purpose |
| --- | --- |
| `ingestion/` | Providers (SEC, Massive, Finnhub), normalisers, the SEC poller, price bars, news, ticker onboarding |
| `orchestration/` | Scheduler, task runs, locks, dispatch, migrations |
| `alerts/` | Materiality rules, classification, news importance, the Slack notifier and its outboxes, the daily digest |
| `filings/` | 8-K item titles, Form 4 XML, XBRL company facts and the key-financials mapping, 10-K sections, diffs and summaries, EDGAR links |
| `research/` | Point-in-time (as-of) data access, the base-rate calculator and the insider-buying study (write-up in [`research/`](research)) |
| `ledger/` | Decision ledger ([journal.md](journal.md)) |
| `api/` | FastAPI app; also serves the built web UI |
| `web/` | React + TypeScript frontend |
| `infra/` | Terraform, Compose files, deploy script, SQL migrations |
| `docs/` | PRD, these docs, decision records, research, screenshots |
