# SentinelStream: product requirements

_As of 29 Nov 2026_

## Summary

SentinelStream is a personal research assistant for a long-horizon US stock investor. It alerts on material SEC filings and news for a watchlist, explains them from the filings themselves, shows what has historically happened after similar events, and keeps an honest record of decisions against a benchmark.

- **User:** one investor, the owner.
- **Scope:** US stocks and ETFs, held for days to months.
- **Deployment:** AWS from the first milestone, deployed automatically on every merge to `main`.

## Problem

Retail investors miss or misread primary-source events, and common retail tools don't say what usually happens next.

- Broker apps, TradingView, screeners and free insider trackers already cover charts, fundamentals and raw alerts well. SentinelStream links out to them rather than rebuilding them.
- Raw filing alerts are now common, so speed alone isn't the goal. Competing with institutions on speed is not attempted.
- **The gaps SentinelStream fills:** alerts limited to the user's watchlist and ranked by materiality; year-over-year filing changes with numbers from XBRL and cited sources; a historical base rate for each event type; a decision ledger measured against a benchmark.

## Goals and non-goals

**Goals**

1. Never miss a material event on the watchlist.
2. Decide with evidence: every alert carries a base rate from history.
3. Measure results honestly against a benchmark.
4. Run as a real, monitored system on AWS with infrastructure as code and CI/CD.

**Non-goals**

- Trade execution or any broker connection
- Options trading, HFT, intraday data or order books
- Buy or sell recommendations
- Charting, screeners or a general fundamentals UI
- Multi-user SaaS

## Product modules

Four modules form a loop on one point-in-time data platform.

```mermaid
flowchart LR
    A[Alert<br/>filings on the watchlist,<br/>ranked by materiality] --> B[Explain<br/>10-K changes,<br/>XBRL numbers, cited]
    B --> C[Evidence<br/>historical base rates]
    C --> D[Journal<br/>decisions vs benchmark]
    D -- outcomes refine base rates --> C
    P[(Point-in-time data platform<br/>SEC EDGAR, XBRL, prices, news)] --> A
    P --> B
    P --> C
    P --> D
```

| Module | What it does | v1 must-haves | Later |
| --- | --- | --- | --- |
| Alert | Watches EDGAR and news for watchlist companies and pushes what matters | 8-K items and Form 4 buys; dedupe; push within minutes; overnight quiet left to Slack's Do Not Disturb (ADR 0009), which covers the digest too | News alerts and a daily digest (M5); earnings calendar |
| Explain | Deep dive on a filing or a company | XBRL key financials; 10-K risk-factor and MD&A changes vs last year; every claim cited | Peer comparison; company relationships |
| Evidence | Research harness that produces base rates | As-of data access; event studies at 1/5/20/60 days vs benchmark; costs; sample size and confidence shown; market and industry scopes | Large-cap scope (M5); news base rates; rank IC across features; sentiment features |
| Journal | Decision log and performance record | Log a decision and thesis from an alert; returns vs QQQ (SPY for reference); alpha and beta split | Position-sizing helper |

## MVP: the walking skeleton

The MVP is the thinnest end-to-end version of Alert, live on AWS.

1. **Watchlist:** seeded tickers, each mapped to its SEC CIK.
2. **Poller:** a scheduled job every 5 minutes reads EDGAR for watchlist companies and stores raw filing metadata, so it can be replayed.
3. **Normaliser:** writes a `filings` table where every row carries `known_at`, the EDGAR acceptance time.
4. **Materiality rules v0:**
    - 8-K items 1.01 (material agreement), 2.02 (results), 4.02 (prior financials unreliable) and 5.02 (director or officer change) = high.
    - Form 4 open-market purchases (transaction code P) = high.
    - Everything else = low, shown in the UI but not pushed.
5. **Notifier:** each high item goes to a Slack channel with a link to the filing, deduplicated by accession number.
6. **Web page:** latest alerts, filterable by ticker, plus a task-runs view.
7. **Ops:** CloudWatch logs and an alarm on failed runs.

**Done when:** a real 8-K from a watchlist company reaches Slack within 10 minutes of acceptance, and deploying is just `git push`.

### Ticker onboarding

Adding a ticker starts an onboarding job that runs through the scheduler and shows as pending, backfilling, then ready:

1. Validate the symbol with the price provider and map it to its SEC CIK.
2. Detect the filer type: a domestic company (10-K, 10-Q, 8-K, Form 4) or a foreign private issuer (20-F, 6-K, no Form 4), and apply the matching alert rules.
3. Backfill two years of filing metadata and daily price bars back to the listing date. Each step is idempotent.
4. Pull XBRL company facts.
5. Backfill a year of Finnhub company news and record the company's press-release source: GlobeNewswire or its investor-relations feed (from M5).
6. Add the ticker to the poller's watch set.

Recent IPOs have short price histories, so their base rates come from similar events at other companies until their own history grows.

## Architecture and deployment

Stage 1 runs the whole stack on one EC2 instance with Docker Compose. It is defined in Terraform and deployed by GitHub Actions through OIDC, so no AWS keys are stored anywhere.

```mermaid
flowchart LR
    GH[GitHub Actions<br/>tests, gitleaks, build] -- push image --> ECR[ECR]
    GH -- deploy --> SSM[Systems Manager<br/>Run Command, Parameter Store]
    subgraph EC2[EC2 t4g.small, Docker Compose]
        API[API + web]
        SCH[Scheduler]
        WRK[Workers]
        PG[(Postgres)]
    end
    ECR --> EC2
    SSM --> EC2
    EC2 --> CW[CloudWatch<br/>logs, alarms]
    EC2 --> S3[S3<br/>raw archive, backups]
    SRC[SEC EDGAR, XBRL,<br/>price provider, news feeds] --> EC2
    EC2 --> SL[Slack alerts]
```

| AWS piece | Role | Stage |
| --- | --- | --- |
| Terraform | Every AWS resource as code | 1 |
| GitHub Actions + IAM OIDC role | Test, build, push and deploy with no stored keys | 1 |
| ECR | Container images, tagged by commit | 1 |
| EC2 (t4g.small) + Docker Compose | API, scheduler, workers, Postgres, web | 1 |
| Systems Manager | Deploy step; secrets in Parameter Store | 1 |
| CloudWatch Logs + alarms | Container logs; alarm on failed runs | 1 |
| S3 | Raw archive of every fetched payload (filings, XBRL, news), never overwritten; nightly database backups | 1 |
| AWS Budgets | Monthly spend alarm | 1 |
| RDS PostgreSQL | Managed database | 2 |
| ECS Fargate + load balancer | Containers without managing a server | 2 |
| S3 + CloudFront | Frontend hosting | 2 |

Region: us-east-1. Stage 1 avoids a NAT gateway and load balancer to keep cost low. Stage 2 is optional.

## Data sources and constraints

| Source | Used for | Cost | Constraint |
| --- | --- | --- | --- |
| SEC EDGAR filings | 8-K, 10-K, 10-Q, 20-F, 6-K, Form 4 | Free | Declared User-Agent and client-side rate limiting |
| SEC XBRL APIs (data.sec.gov) | Financial numbers for Explain | Free | Companies use different tags for the same item, so a mapping layer is needed |
| Massive | Daily price bars, market-wide daily bars, stock splits | Free plan | 5 requests a minute; two years of history |
| Finnhub | Company news (M5) | Free tier | One year of company news; 60 requests a minute; an API key in Parameter Store |
| GlobeNewswire | Press releases (M5) | Free | Recent items only, no archive; carries only companies that use this wire; tickers are linked by SentinelStream, with a confidence |
| Company investor-relations (IR) feeds | Press releases (M5) | Free | One feed per company on its own website, with no standard format; some have none, and a site redesign can break one |
| Slack incoming webhook | Alert push | Free | None |
| Claude API | 10-K change summaries (M3); page assistant (M6) | Pay per use | A separate API key for each use, both in one dedicated workspace (not Default, whose limits can't be set); the app's daily quota limits the assistant, and that workspace's spend cap is a backstop for both; numbers only from data; cite-or-reject |

**Known data limits:** historical index membership isn't free, so any research universe is approximate and documented as such (survivorship bias). Price adjustments for splits and dividends come from the bar provider and must be checked. The free price plan serves two years of history and drops the oldest day each day, so market-wide bars are stored daily and history grows from there.

## Success metrics

| Metric | Target |
| --- | --- |
| Alert latency (EDGAR acceptance to Slack) | Median under 10 minutes |
| Press-release latency (publication to Slack) | Median under 15 minutes, measured only for releases with a precise publish time (GlobeNewswire gives one); releases whose feed gives only a date are reported separately, from `first_seen_at` to Slack |
| Missed material filings on the watchlist | 0 per month, checked against the EDGAR daily index |
| Deployment | Every merge to `main` deploys automatically; rollback = redeploy the previous image tag |
| Pipeline reliability | At least 99% of scheduled runs succeed each week |
| Research correctness | Lookahead blocked by tests; reproduces the direction of a published insider-buying effect |
| Daily digest | Arrives at its scheduled time every scheduled day, including days with no material events |
| AWS cost, stage 1 | US$30 a month or less |

## Milestones

| Milestone | Status or dates | Done when |
| --- | --- | --- |
| M0 Showcase repo on AWS | Done, Nov 2026 | Public repo with CI (tests + gitleaks), Terraform, auto-deploy to EC2; core prototype modules carried over |
| M1 Alerts live | Built; the last check waits for a qualifying watchlist 8-K | Watchlist 8-K and Form 4 alerts reach Slack within 10 minutes; ticker onboarding job |
| M2 Evidence harness | Done, Nov 2026 | As-of data access with lookahead tests; event studies with costs; a base rate on each alert; insider-buying study |
| M3 Explain | Done, Nov 2026 | XBRL fundamentals; 10-K year-over-year diff with citations |
| M4 Journal | Done, Nov 2026 | Decision ledger; returns vs QQQ with an alpha and beta split |
| Docs and polish | Done, 1 Dec 2026 | README brought up to date; UI and interaction polish |
| M5 Events, news and digest | 1 Dec 2026 – 10 Jan 2027 (week 1 started early) | See below |
| M6 Ask about this page | 11 – 17 Jan 2027 | See below |
| Later | Not scheduled | News base rates (they need a year of news for many companies); earnings events and post-earnings drift; lockup expiries for recent IPOs; scoring of alerts and decisions; read-only lookups for the assistant |
| AWS stage 2 (optional) | Not scheduled | RDS, ECS Fargate, S3 + CloudFront |

If time runs short, cut from the bottom (stage 2 first, then M6, then M5's week 4).

### M5: events, news and a daily digest

M5 moves SentinelStream from SEC filings alone to events from several sources on one time model, and makes base rates fit the stocks on the watchlist. It builds on what M2 already loads: market-wide daily bars, market-wide 8-K items and base rates by market and industry.

| Week | Work | Done when |
| --- | --- | --- |
| 1 (1–13 Dec) | ADRs for `events`, the S3 raw layer and the digest. `events` is a common index that points at the source tables: `filings` stays as it is and the Alerts list reads from `events`. `events` holds watchlist events only: market-wide research data (`market_8k_filings` and the like) stays in separate research tables, as `market_8k_filings` is kept apart from `filings` today, so it never floods the Alerts list. Columns: `source`, `event_type`, `ticker`, `link_confidence`, `published_at`, `first_seen_at`, `known_at`, `payload_ref`. Raw payloads go to S3 unchanged, partitioned by source and date (news batched hourly; XBRL stored only when its content changes). A daily digest to Slack at 17:30 New York time every day, weekends included, sent even on quiet days. It reports events, not prices: Massive serves a day's prices only after New York midnight, and 17:30 already covers the close and most after-hours earnings releases. It also lists the watchlist's 8-K items 7.01 and 8.01 (Regulation FD and other events, often press releases such as trial results), which stay unpushed | The Alerts list and base rates are the same before and after `events`; the digest arrives on schedule with poll and event counts |
| 2–3 (14–27 Dec; ADR 0019 started early, on 1 Dec) | ADR 0019 first: rate limits shared through Postgres, then the alert-only worker, so two workers never exceed SEC's 10 requests a second together and news never delays the 5-minute SEC poll. Finnhub gets its own shared limit (60 a minute) beside SEC's and Massive's. News from Finnhub, and from GlobeNewswire for the watchlist companies that use it, into `events`: SimHash dedupe across sources, `known_at`, ticker linking as its own step with a confidence, rules-based sentiment v1 as a versioned derived layer. Slack gets only a company's own press releases with a high-confidence ticker link; other news shows in the app and the digest. A one-time backfill of a year of Finnhub company news for the watchlist, timed by Finnhub's publish time only and marked as backfilled; backfilled rows never go to Slack or the digest. The Alerts list shows SEC filings and company press releases by default, with other news behind a filter. The news ADR settles the poll interval; the 15-minute target implies about every 5 minutes | One story from several sources appears once; Slack is not flooded and backfilled rows never reach it; press releases with a precise publish time reach Slack in a median under 15 minutes; sentiment can be recomputed from the raw payloads when the rules change |
| 4 (28 Dec – 3 Jan) | A large-cap base-rate scope beside `market` and `sic2`, cut by traded value from market bars, measured before each event. A check that market-wide bars are stored every trading day | An alert on a large company shows a large-cap base rate; the bar history has no missing trading days |
| 5 (4–10 Jan) | Holiday slack and loose ends | — |

New dependencies: `boto3` for S3; feeds parsed with `defusedxml`, already a dependency. A free Finnhub key goes in Parameter Store and `.env.example`.

Not in M5: news base rates (they need a year of news for many companies, not just the watchlist, which is too heavy for now), cross-sectional scoring or portfolio backtests, paid consensus estimates, a longer price backfill than the free plan allows, point-in-time index membership, and model-based sentiment (FinBERT stays in the prototype).

**To settle during M5:**

- Where each watchlist company's press releases come from (week 2). Check each company's investor-relations site and recent releases, then choose: IR feeds alone (one kind of source for every company), or GlobeNewswire for the companies that use it and IR feeds for the rest. Business Wire and PR Newswire have no free feed. A company with neither is only partly covered by its 8-Ks: results always (Item 2.02, usually at the same time as the release, though the rule allows four business days), other news only when the company chooses to file it under Item 7.01 or 8.01, sometimes days later, and product or partnership news often never. The 15-minute press-release target decides close calls: if a company's IR feed often lags past it, use GlobeNewswire for that company where it is available.

### M6: Ask about this page

M6 adds an assistant that answers questions about the page on screen, in plain words, from the same data the page shows. It is a learning aid, not an adviser.

| Part | Plan |
| --- | --- |
| Context | The browser sends only the page type, the item's identifier and the question. The server builds the context with the same functions behind each page (an alert and its base rates, a ticker's financials and 10-K changes, the Journal), adds the glossary entries for terms on that page, and builds this context once, when the conversation starts. The text is stored with the conversation and resent on every follow-up, so follow-ups see exactly the same numbers even after the 06:00 New York base-rate run replaces the day's figures |
| Conversation | Multi-turn: the server keeps the history and resends it, with prompt caching on the unchanged start. Answers stream in. Conversations are stored in Postgres |
| Rules | Numbers only from the page data. After each answer, every number is matched against the stored context, allowing for format and rounding ("+12%" matches 0.1203); one that doesn't match, such as a worked sum or an example in an explanation, is marked "not from the page" on screen rather than blocked, and the test questions measure how often that happens; claims about a company cite the data or the filing section; general explanations of terms are labelled as such; no buy or sell advice (ground rule 7); filing and news text is treated as data, never as instructions |
| Access and cost | Behind sign-in only. The assistant has its own API key, separate from the 10-K summaries' key, so its usage shows on its own and it can be revoked alone; both keys stay on the server. Both keys live in one dedicated SentinelStream workspace, not the Default workspace, whose limits can't be set. The existing 10-K summaries key is replaced by a new one created there, and its Parameter Store value updated. The app's daily request and token quota is what limits the assistant, with `max_tokens` on every call; past the quota, the panel says so and 10-K summaries keep working. The workspace's monthly spend cap is a backstop for both: reaching it would stop the summaries too, so the quota is set well below it |
| Interface | An "Ask" button in the top bar opens a side panel that names the page and item it is about |
| Model | Chosen on a settings page from a fixed list (Claude Haiku 5.5 by default, Sonnet 5.5, Opus 5.5), so switching needs no code change or redeploy. Each answer records the model that wrote it, and the test questions can be run against any model on the list |

**Done when:** the panel answers follow-up questions on an alert, a ticker page and the Journal; a set of 20 to 30 test questions passes (numbers traceable to the context, refusal of buy or sell questions, "the page doesn't say" when the data can't answer); the daily quota is enforced, and both keys are in the dedicated workspace with its spend cap set.

**Later:** read-only lookups (another filing, another ticker's financials, a base rate) that let it answer across pages.

To settle in its ADR: whether Journal data may be sent, how long conversations are kept, and the monthly budget. How ground rule 6 applies to chat answers is written down there too.

## Risks

- **AWS cost surprises:** Budgets alarm from day 1; no NAT gateway or load balancer in stage 1.
- **EDGAR throttling:** declared User-Agent, backoff and caching.
- **Small samples for rare events:** base rates always show sample size and a confidence range, and pool across similar stocks when the sample is small.
- **LLM errors:** numbers come only from XBRL or the page data; text claims without a citation are rejected; the assistant's answers are checked against a fixed set of test questions.
- **API spend:** the assistant has its own key and a daily quota enforced by the app, set well below the spend cap of the dedicated SentinelStream workspace, which is a backstop for both keys.
- **Scope creep:** options stay out of the core milestones.
