# SentinelStream: guide for coding agents

SentinelStream (SS) is a personal research assistant for a long-horizon US stock investor. It alerts on material SEC filings for a watchlist, explains them from the filings themselves, shows what has historically happened after similar events, and keeps a decision ledger measured against a benchmark.

Read `docs/PRD.md` for the full product spec and milestones. This file is the working agreement for anyone (human or agent) writing code here.

## Current milestone: M5, events, news and digest (1 Dec 2026 – 10 Jan 2027)

M5 moves SS from SEC filings alone to events from several sources on one time model, and makes base rates fit the stocks on the watchlist. It builds on what M2 already loads: market-wide bars (ADR 0012), market-wide 8-K items (ADR 0017) and base rates by market and industry (ADR 0018). The docs and polish week finished early, so week 1 starts on 1 Dec 2026 instead of 7 Dec (owner's decision, 1 Dec 2026); the later weeks keep their dates. The full plan, by week, is in `docs/PRD.md`. Before week 1 code, write ADRs for the `events` table, the S3 raw layer and the daily digest (ADRs 0029, 0030 and 0031, accepted 1 Dec 2026); the large-cap scope gets its ADR in week 4. Open questions are listed in the PRD's M5 section. The news ADR is [ADR 0032](docs/decisions/0032-news.md) (accepted 2 Dec 2026): Finnhub as the only news source, polled every 5 minutes, with importance judged by Claude Haiku. ADR 0019 (alert-only worker) is approved: build it at the start of week 2, before news polling. Week 2 started early with ADR 0019 on 1 Dec 2026, once week 1's code was deployed (owner's decision); the shared rate limits come first, then the alert-only worker. It is done when every box is ticked:

- [x] An `events` table as a common index that points at the source tables (`source`, `event_type`, `ticker`, `link_confidence`, `published_at`, `first_seen_at`, `known_at`, `payload_ref`), for watchlist events only (market-wide research data stays in separate tables); `filings` stays as it is, the Alerts list reads from `events`, and alerts and base rates are the same before and after
- [x] Raw payloads stored in S3 unchanged, partitioned by source and date, never overwritten; news batched hourly; XBRL stored only when its content changes
- [x] Daily digest to Slack at 17:30 New York time every day, weekends included, sent even on quiet days; events only, no prices, with poll and event counts; it also lists the watchlist's 8-K items 7.01 and 8.01, which are not pushed
- [x] ADR 0019: rate limits shared through Postgres first (SEC, Massive, and Finnhub at 60 a minute), then the alert-only worker, so two workers never exceed SEC's 10 requests a second and news work never delays the SEC poll
- [x] News from Finnhub into `events` (the only news source for now, ADR 0032): SimHash grouping so copies of one article carried by several outlets appear once, `known_at`, ticker linking as its own step with a confidence
- [x] Slack gets only important watchlist news: stories about the company judged high by Claude Haiku (rules as the fallback, shown but never pushed), with the reason and a quote, at most 3 per company a day, follow-ups of news already seen not pushed (4 Dec 2026), behind an on/off switch in the app; pushed news reaches Slack in a median under 15 minutes of first appearing in Finnhub, while Finnhub's own delay after publication (a median of about an hour on 2–3 Dec) is reported in the digest rather than counted (owner's choice, 4 Dec 2026); other news shows in the app and the digest; the Alerts page became **Events** (4 Dec 2026, owner's choice, reversing 2 Dec's "opens on SEC filings"): it opens on a News tab that shows High news by default (other news behind an All filter), with Filings as the second tab, and each tab counts today's High items
- [x] Rules-based sentiment v1 (carried over from the prototype) as a versioned derived layer that can be recomputed from the raw payloads
- [ ] A large-cap base-rate scope beside `market` and `sic2`, cut by traded value from market bars measured before each event, so an alert on a large company shows a large-cap base rate
- [ ] A one-time backfill of a year of Finnhub company news for the watchlist into `events`, timed by Finnhub's publish time and marked as backfilled, and never sent to Slack or the digest; onboarding does the same for each ticker added later
- [x] A check that market-wide bars are stored every trading day, so history grows past the price plan's two-year window

Not in M5: news base rates (they need a year of news for many companies, too heavy for now), cross-sectional scoring or portfolio backtests, paid consensus estimates, point-in-time index membership, and FinBERT (it stays in the prototype). Next after M5 is **M6, Ask about this page** (11 – 17 Jan 2027, see `docs/PRD.md`). AWS stage 2 stays optional and unscheduled.

### M4, journal: done

All five boxes were ticked on 28 Nov 2026: the decision ledger (ADR 0025), the Journal page and "Log a decision" on Alert detail, scores against QQQ and SPY (ADR 0026), alpha and beta (ADR 0027), and the Journal page's record of calls and my-money view (ADR 0028).

### M3, explain: done

All seven boxes were ticked on 28 Nov 2026: key financials from XBRL (ADR 0020), XBRL facts kept current (ADR 0021), the ticker page, 10-K sections (ADR 0022), the year-over-year 10-K diff (ADR 0023), 10-K changes on the ticker page, and cited change summaries by Claude (ADR 0024). NBIS files 20-F, not 10-K: it gets key financials (fiscal years only), and its text diff comes later.

### M2, evidence harness: done

All eight boxes were ticked on 28 Nov 2026: the as-of layer (ADR 0011), market-wide bars (ADR 0012), splits (ADR 0013), insider purchases (ADR 0014), the base-rate calculator (ADR 0015), 8-K history (ADR 0017), base rates on high alerts (ADR 0018) and the insider-buying write-up (`docs/research/insider-buying.md`). ADR 0019 (alert-only worker, shared rate limits) was approved by the owner on 29 Nov 2026; it is built at the start of M5 week 2.

### M1, alerts live: one box left

M1 is built: the SEC poller every 5 minutes, filing-to-issuer links, materiality rules v0, the Slack notifier, the Alerts, Alert detail and Watchlist pages, ticker onboarding and the `task_run_failed` alarm line. Its last box waits for a watchlist company to file a qualifying 8-K (owner's decision, 27 Nov 2026). Tick it when that happens:

- [ ] A real 8-K from a watchlist company reaches Slack within 10 minutes of EDGAR acceptance, checked from stored acceptance and delivery times

## Architecture (stage 1)

One EC2 instance runs Docker Compose with six services: `api` (FastAPI, also serves the built frontend), `scheduler`, `alert-worker` (only the SEC poll and the daily digest, so alerts never wait behind other work; ADR 0019), `worker`, `research-worker` (long research calculations; ADR 0016), `postgres`. Provider rate limits are token buckets in Postgres shared by every process (ADR 0019). GitHub Actions authenticates to AWS with OIDC, so no AWS keys are stored anywhere. Secrets live in SSM Parameter Store and are injected at container start.

```
GitHub Actions ──push──► ECR ──pull──► EC2 (Docker Compose: api, scheduler, alert-worker, worker, research-worker, postgres)
       └──────deploy via SSM Run Command──────┘          │
                                     CloudWatch Logs ◄────┤
                                     S3 (filing archive, DB backups) ◄─┘
```

Stage 2 (RDS, ECS Fargate, S3 + CloudFront) is optional and not scheduled. Don't add a NAT gateway or load balancer in stage 1: they dominate cost at this size.

## Target repo layout

```
sentinelstream/
  ingestion/        # providers, normalisers, raw → normalised
  orchestration/    # scheduler, task_runs, locks, dispatch
  alerts/           # materiality rules, notifiers (M1)
  research/         # as-of data access, event studies, evaluation (M2)
  filings/          # XBRL and filing diff (M3)
  ledger/           # decisions and performance (M4)
  api/              # FastAPI app
  web/              # React + TypeScript frontend
  infra/
    terraform/      # AWS stage 1
    compose/        # docker-compose files
    migrations/     # baseline + forward-only SQL
  docs/             # PRD, architecture, decision records (docs/decisions/NNNN-title.md)
  .github/workflows/
```

## Carry-over from the prototype

The private prototype (`sentinelstream-prototype`) has working code. **Copy and adapt it; don't rewrite it.** Keep the app runnable after every step.

| Carry over | Leave in the prototype |
| --- | --- |
| Ingestion: SEC EDGAR client, Massive bars, Finnhub (M5) | AI market brief / Market Pulse |
| Raw → normalised boundary, lineage, idempotent upserts | Topics, Research browser, financial dictionary |
| Scheduler, `task_runs`, advisory locks, dispatch, run reconciliation | Holdings and the RLS unlock flow |
| Rate limiting, retries with backoff, `Retry-After` handling | Two-pass event LLM pipeline |
| Rules-based sentiment, outcome evaluation | Discovery-engine experiments, FinBERT scorer (and torch/transformers) |
| Company Context (SEC + structured LLM outputs) | Java/Spring and Redis code from early history |
| Task Operations UI, session auth | |

## Ground rules

1. **Secrets never enter git.** Only `.env.example` with placeholder values. gitleaks runs in CI and as a pre-commit hook. AWS access from CI is OIDC only.
2. **Point-in-time correctness.** Every fact row carries `known_at` (when it became public: EDGAR acceptance time, bar close, article publish time). Research code reads data only through the as-of access layer, which enforces `known_at < as_of`. Tests must prove that lookahead is blocked.
3. **Idempotent writes.** Upsert on stable business keys (accession number, provider ID, symbol + trading date). Every job must be safe to rerun.
4. **All background work goes through the scheduler.** Manual triggers insert pending `task_runs` rows and return `202`. Overlapping runs end as `skipped` under advisory locks. Runs end in explicit `succeeded`, `partial`, `skipped` or `failed` states.
5. **Be a good citizen to data providers.** SEC requests send a descriptive User-Agent from config and are rate-limited client-side. All HTTP calls retry with exponential backoff and honour `Retry-After`. Missing credentials fail the job with a clear error, never with placeholder data.
6. **Numbers come from data, not models.** Financial figures come from SEC XBRL. Any LLM output is schema-validated, and any claim without a citation to a filing section is rejected.
7. **No trading.** No broker integration, no order code, no buy/sell recommendation language in the UI or alerts.
8. **Small, demoable steps.** Small PRs, each leaving the app runnable. Every Friday the `main` branch must be demoable.

## Product decisions already made

- **Watchlist seed:** NVDA, SPCX (SpaceX), ANT (Anthropic), GOOGL (Alphabet), AMZN, NBIS (Nebius). More tickers are added later through the onboarding job.
- **Filer types differ.** Domestic filers produce 10-K, 10-Q, 8-K and Form 4. Foreign private issuers (NBIS) produce 20-F and 6-K, and their insiders are usually exempt from Form 4 (but NBIS insiders have filed Forms 3 and 4 since March 2026). Current-report alert rules (8-K against 6-K) branch on filer type; the Form 4 rule applies to every filer type (ADR 0008).
- **Benchmark:** QQQ, with SPY shown for reference.
- **AWS:** new account, Free plan, region us-east-1.
- **Alerts:** Slack incoming webhook. Keep the notifier behind an interface so email or Telegram can be added later.
- **Materiality rules v0:** 8-K items 1.01, 2.02, 4.02 and 5.02, plus Form 4 open-market purchases (code P), are high and pushed. Everything else is low and shown in the UI only.
- **Ticker onboarding job:** validate symbol → map to SEC CIK → detect filer type → backfill 2 years of filing metadata and price bars from listing date → pull XBRL company facts → from M5, backfill a year of Finnhub news → add to the poller's watch set. Status shown as pending, backfilling, ready.

## Stack and conventions

- **Backend:** Python 3.11, FastAPI, Pydantic v2, httpx, psycopg2. Tests with pytest; format with Black, lint with Ruff.
- **Frontend:** React 18, TypeScript, Vite, Ant Design, Tailwind CSS. Tests with Vitest; ESLint and Prettier. Read `web/DESIGN.md` before any UI work; it overrides the reference screenshots.
- **Database:** PostgreSQL. Forward-only SQL migrations with a `schema_migrations` ledger, applied under an advisory lock at startup.
- **Infra:** Terraform, Docker Compose, GitHub Actions.
- **Commits:** imperative subject line, one logical change per commit.
- **Decision records:** any non-obvious architecture choice gets a short `docs/decisions/NNNN-title.md` (context, decision, consequences).

## Definition of done for any change

- Tests added or updated, and the full suite passes locally and in CI
- Lint and format checks pass; gitleaks is clean
- No new secrets, no placeholder data paths
- README or docs updated if behaviour or setup changed
- The app still starts with `docker compose up`
