# Roadmap and scope

Where each milestone stands. The plan behind each one, week by week, is in the [PRD](PRD.md#milestones).

| Milestone | Status | What it delivers |
| --- | --- | --- |
| **M0** Showcase repo on AWS | Done, Nov 2026 | CI with gitleaks, Terraform for stage 1, auto-deploy to EC2 on merge, scheduler and worker, SEC filings and daily price ingestion, sign-in, the Tasks page, and a read-only Alerts list of stored filings |
| **M1** Alerts live | Built; waiting on a live 8-K | Materiality rules v0 (8-K items 1.01, 2.02, 4.02, 5.02 and Form 4 open-market purchases), Slack alerts deduplicated by accession number, ticker onboarding with the Watchlist page, materiality and Slack delivery on the Alerts page, an Alert detail page with acceptance-to-Slack timing, and the `task_run_failed` alarm. The last check, a real watchlist 8-K reaching Slack within 10 minutes of EDGAR acceptance, waits for one to be filed |
| **M2** Evidence harness | Done, Nov 2026 | As-of data access with tests proving lookahead is blocked, event studies with costs, a base rate (with sample size) on every high alert, and the [insider-buying study](research/insider-buying.md) |
| **M3** Explain | Done, Nov 2026 | XBRL fundamentals and a year-over-year 10-K diff with citations to filing sections |
| **M4** Journal | Done, Nov 2026 | Decision ledger, and returns against QQQ split into alpha and beta ([journal.md](journal.md)) |
| Docs and polish | Done, 1 Dec 2026 | README brought up to date; UI and interaction polish, including the Alerts redesign (high filings by default, company chips, day headings, a plain description on every row, Materiality and Slack in one cell, and the alert detail reordered) |
| **M5** Events, news and digest | In progress, 1 Dec 2026 – 10 Jan 2027 | One `events` table for filings and news with `known_at`, raw payloads kept in S3, a daily Slack digest, news with cross-source dedupe and versioned rules-based sentiment, and a base rate for large companies |
| **M6** Ask about this page | Planned, 11 – 17 Jan 2027 | A side panel that answers questions about the page on screen from the same data the page shows, behind sign-in, with its own API key and a daily quota |
| AWS stage 2 | Optional | RDS, ECS Fargate, S3 and CloudFront |

## Out of scope

Trade execution and broker connections; buy or sell recommendations; options, intraday data and order books; charting, screeners and a general fundamentals UI; and multi-user SaaS. Broker apps and TradingView already cover those well.

## Watchlist

NVDA, SPCX (SpaceX), ANT (Anthropic), GOOGL, AMZN and NBIS (Nebius, a foreign private issuer that files 20-F and 6-K, though its insiders file Form 4), with QQQ as the benchmark and SPY for reference. More tickers are added on the Watchlist page.
