# Background tasks

All background work goes through `task_runs` ([ADR 0003](decisions/0003-scheduler-and-worker.md)). The `scheduler` enqueues due tasks as pending runs, and the worker that serves each task's queue claims and runs them. Each task belongs to one queue:

- `alerts`, served by `alert-worker`: the polls and the digest, which must never wait behind long work ([ADR 0019](decisions/0019-alert-worker-and-shared-rate-limits.md))
- `default`, served by `worker`: ingestion, onboarding, backfills and the raw archive
- `research`, served by `research-worker`: long calculations ([ADR 0016](decisions/0016-research-worker.md))

Queue a run with **Run now** on the Tasks page, or from the command line:

```sh
docker compose exec worker python -m orchestration.enqueue ingest_sec_filings   # prints the run id
docker compose logs -f alert-worker   # the polls run here; other tasks log in worker or research-worker
```

On EC2, in an SSM session: `sudo docker exec sentinelstream-worker-1 python -m orchestration.enqueue <task_id>`.

## Task list

Schedules are in New York time (ET) unless they are intervals. A task fails with a clear error while a setting it needs is empty; settings are described in [development.md](development.md#settings).

| Task | Queue | Schedule | Needs | What it does |
| --- | --- | --- | --- | --- |
| `ingest_sec_filings` | alerts | Every 5 min | `SEC_USER_AGENT`, `SLACK_WEBHOOK_URL` | Polls EDGAR for the watchlist's new filings, classifies them, and pushes high ones to Slack ([ADR 0004](decisions/0004-sec-filings-ingestion.md), [0008](decisions/0008-materiality-rules-v0.md), [0009](decisions/0009-slack-notifier.md)) |
| `ingest_news` | alerts | Every 5 min | `FINNHUB_API_KEY`, `SLACK_WEBHOOK_URL`; `ANTHROPIC_API_KEY` optional | Fetches the watchlist's news, judges importance and pushes High stories ([ADR 0032](decisions/0032-news.md)) |
| `send_daily_digest` | alerts | Daily 17:30 | `SLACK_WEBHOOK_URL` | One Slack message a day, sent even on quiet days ([ADR 0031](decisions/0031-daily-digest.md)) |
| `onboard_tickers` | default | Daily 19:00, and when a ticker is added | `SEC_USER_AGENT`, `MASSIVE_API_KEY` | Ties a new ticker to its SEC issuer and loads two years of history ([ADR 0010](decisions/0010-ticker-onboarding.md)) |
| `ingest_prices` | default | Daily 05:00 | `MASSIVE_API_KEY` | Split-adjusted daily bars for the watchlist |
| `ingest_market_bars` | default | Every 10 min | `MASSIVE_API_KEY` | As-traded daily bars for every US stock, two years back ([ADR 0012](decisions/0012-market-wide-daily-bars.md)) |
| `ingest_splits` | default | Daily 17:00 | `MASSIVE_API_KEY` | Every US stock split ([ADR 0013](decisions/0013-stock-splits.md)) |
| `ingest_insider_datasets` | default | Every hour | `SEC_USER_AGENT` | Every Form 3, 4 and 5 transaction from SEC's quarterly datasets ([ADR 0014](decisions/0014-insider-transactions-data-sets.md)) |
| `ingest_market_8k` | default | Every 10 min | `SEC_USER_AGENT` | Every 8-K of the last two years, with items and acceptance time ([ADR 0017](decisions/0017-market-wide-8k-history.md)) |
| `refresh_xbrl_facts` | default | Every hour | `SEC_USER_AGENT` | XBRL facts of each new 10-Q, 10-K or 20-F ([ADR 0021](decisions/0021-xbrl-refresh.md)) |
| `extract_10k_sections` | default | Every hour | `SEC_USER_AGENT` | Risk factors and MD&A from the two latest 10-Ks ([ADR 0022](decisions/0022-10k-sections.md)) |
| `backfill_news` | default | Every 5 min | `FINNHUB_API_KEY` | A year of each watchlist company's news, as history that is never pushed ([ADR 0032](decisions/0032-news.md)) |
| `archive_raw_payloads` | default | Every hour | `DATA_BUCKET` | Moves buffered raw responses to S3 ([ADR 0030](decisions/0030-raw-payload-layer.md)) |
| `compute_base_rates` | research | Daily 06:00 | none | Base rates for every kind of high alert, by market, by large company and by industry ([ADR 0015](decisions/0015-base-rate-calculator.md), [0018](decisions/0018-alert-base-rates.md), [0034](decisions/0034-large-cap-base-rates.md)) |
| `check_market_bars` | research | Daily 08:00 | none | Fails loudly if a trading day's market-wide bars are missing or look partial |
| `diff_10k_sections` | research | Every hour | none | Paragraphs added, removed and changed since the year before ([ADR 0023](decisions/0023-10k-year-over-year-diff.md)) |
| `summarize_10k_changes` | research | Every hour | `ANTHROPIC_API_KEY` | Cited summaries of the most significant 10-K changes ([ADR 0024](decisions/0024-10k-change-summaries.md)) |
| `score_news_sentiment` | research | Every 10 min | none | Versioned rules-based sentiment for every story ([ADR 0033](decisions/0033-news-sentiment.md)) |

## Details

**Onboarding and XBRL.** Adding a ticker (`POST /api/instruments`) queues `onboard_tickers`, which ties it to its SEC issuer and loads two years of filings, daily prices and XBRL facts before marking it ready. After that, `refresh_xbrl_facts` loads the XBRL facts of each new 10-Q, 10-K or 20-F within the hour.

**10-K changes.** `extract_10k_sections` reads risk factors (Item 1A) and MD&A (Item 7) from each company's two latest 10-Ks as numbered paragraphs. `diff_10k_sections` then finds the paragraphs added, removed and changed since the year before. `summarize_10k_changes` has Claude write a few points on the most significant changes, each citing the changes it rests on; points without a valid citation are rejected.

**Raw payloads.** The jobs keep each response they parse, unchanged, and `archive_raw_payloads` moves those copies to the S3 data bucket every hour, one object per source, kind and hour. Without `DATA_BUCKET`, jobs keep buffering in Postgres and only the archive run fails.

**Daily digest.** At 17:30 New York time every day, `send_daily_digest` posts one Slack message to the alerts channel: the watchlist's high filings, the 8-K items 7.01 and 8.01 that were not pushed, a count of everything else, the news judged High (and whether each was sent) or Medium, a count of other news per company, how the SEC and news polls ran, and how late news was: how long Finnhub took to show articles after publication, and how long SentinelStream took to send alerts after first seeing them. It is sent even on a quiet day, so silence in the channel means something stopped.

**News.** Every 5 minutes, `ingest_news` fetches the watchlist's news from Finnhub, groups copies of one article into a story, and links each story to the watchlist companies its headline or summary names, with a confidence. In the same run, Claude Haiku judges how important each new story about a company is, with a reason and a quote that must appear in the story; when it can't (no `ANTHROPIC_API_KEY`, an error, or `NEWS_SCORING_DAILY_LIMIT` calls already made today, 500 by default), keyword rules judge it instead. Stories Claude judged High go to Slack, starting "News ·", unless they are follow-ups of important news already seen for the company in the last 3 days, at most 3 per company a New York day, while the **Slack news alerts** switch on the Events page's News tab is on; filing alerts never read the switch. `backfill_news` loads a year of each watchlist company's news as history, one company and day per request, oldest first, and does the same for a company added later. `score_news_sentiment` gives every story a rules-based sentiment carried over from the prototype (positive, neutral or negative, with the words that matched), versioned so a new rule set recomputes them all.

**Slack without a webhook.** While `SLACK_WEBHOOK_URL` is empty, a poll (filings or news) with an alert to send ends `partial` and the alert waits.
