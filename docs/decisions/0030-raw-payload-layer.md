# 0030: Raw payloads kept unchanged in S3

Status: accepted, 1 Dec 2026 (owner merged #81). Built in M5 week 1; the news sources join it in week 2.

## Context

SentinelStream keeps only what it parsed out of each response: filing metadata from SEC's submissions JSON, Form 4 rows from the XML, key financials from XBRL company facts, 10-K sections from the document, bars from Massive. The responses themselves are thrown away. That has three costs:

- **Nothing can be re-derived.** M5 adds rules-based sentiment as a versioned layer that must be recomputable when the rules change. That needs the news text exactly as it arrived, and the same goes for any parser fix: today a Form 4 parsing bug means fetching every Form 4 again.
- **Some sources forget.** Massive's free plan serves two years of bars, so a day that ages out can't be fetched again. GlobeNewswire keeps only recent items. A company feed shows its latest releases and can change shape on a site redesign.
- **No record of what we saw.** When a number looks wrong there is no copy of the response it came from.

The stage-1 bucket already exists for this (`sentinelstream-data-…`, Terraform `storage.tf`): versioning on, encryption, public access blocked, TLS only. The instance role can list it and get and put objects, but not delete them, and the instance's metadata hop limit (2) lets containers use that role. `filings.raw_s3_key` and `raw_sha256` were added in the baseline for this, and nothing fills them.

## Decision

**What is kept.** Every response a job parses into a stored fact, for the watchlist, plus the market-wide bars that can't be fetched again:

| Source | Kind | When | Subject |
| --- | --- | --- | --- |
| `sec` | `submissions` | when its content changed since the last copy kept | CIK |
| `sec` | `form4` | every Form 4 XML read | accession number |
| `sec` | `companyfacts` | when its content changed (the PRD's "XBRL only when it changes") | CIK |
| `sec` | `tenk` | every 10-K document read for its sections | accession number |
| `massive` | `grouped_daily` | every trading day loaded | date |
| `finnhub`, `globenewswire`, `ir_feed` | `news` | every response (week 2) | symbol or feed |

Market-wide SEC data (quarterly indexes, other companies' submissions, the insider datasets) stays out: SEC keeps it public, and it is research input, not something an alert was built from. Responses that fail (HTTP errors) aren't kept; the run's error already records them.

**Unchanged** means the response body's bytes, with its SHA-256. Every source here sends text (JSON, XML, HTML), stored as text when it is valid UTF-8, so the bytes and hash can be reproduced exactly, and as base64 otherwise.

**Two steps: buffer in Postgres, archive hourly.** A job never calls S3 itself:

1. The job inserts the response into `raw_items`, in the same transaction as the facts parsed from it. For kinds kept "when changed", it first compares the hash with the latest row for the same source, kind and subject and stores nothing if they match.
2. A new hourly task, `archive_raw_payloads`, on the default worker, takes every row not yet archived, groups them by source, kind and the UTC hour they were fetched, and writes one gzipped JSON Lines object per group. One line per item: `sha256`, `fetched_at`, `url`, `subject`, `content_type`, and `body` (or `body_b64`). Each row then gets its object key, and its body is dropped from Postgres.

```sql
CREATE TABLE raw_items (
  id           BIGSERIAL PRIMARY KEY,
  source       TEXT NOT NULL,
  kind         TEXT NOT NULL,
  subject      TEXT NOT NULL,
  url          TEXT NOT NULL,
  content_type TEXT,
  sha256       TEXT NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  bytes        INTEGER NOT NULL,
  fetched_at   TIMESTAMPTZ NOT NULL,
  body         BYTEA,       -- gzipped; NULL once archived
  s3_key       TEXT,        -- set once archived
  task_run_id  BIGINT REFERENCES task_runs (id),
  CHECK ((body IS NULL) <> (s3_key IS NULL))
);
CREATE INDEX idx_raw_items_latest ON raw_items (source, kind, subject, fetched_at DESC);
CREATE INDEX idx_raw_items_pending ON raw_items (id) WHERE s3_key IS NULL;
```

Why not write to S3 inside the job: the SEC poll is the alert path, and an S3 outage or a slow upload must never hold up an alert or fail the poll. Writing a row is local and fast, the buffer survives restarts, and batching keeps the object count at a few hundred a day instead of one object per Form 4.

**Keys, partitioned by source and date, never overwritten:**

```
raw/{source}/{kind}/{YYYY-MM-DD}/{HH}-{part}.jsonl.gz      e.g. raw/sec/form4/2026-12-08/15-0.jsonl.gz
```

The date and hour are UTC, from `fetched_at`. `part` counts up: a row committed after its hour was archived (a long backfill) goes into the next part, so no object is ever rewritten to add it. Each upload is a conditional put (`If-None-Match: *`), which S3 refuses if the key exists. On a refusal the task reads the object back. If its lines hash to the same items (a rerun after a crash between upload and commit), the rows are marked archived; if not, the run fails loudly. The instance role has no delete permission, and versioning keeps anything overwritten by mistake.

**Lineage.** A fact that came from a response points at its `raw_items` row: `filings.raw_s3_key` and `raw_sha256` are filled for Form 4s from their XML item, and the news table in week 2 gets `raw_item_id`. To recompute sentiment, the job reads the news rows' items: from Postgres while not yet archived, then from S3.

**Settings.** The bucket's name reaches the app as `DATA_BUCKET` (a String in Parameter Store, from Terraform's `data_bucket` output), and `boto3` is the new dependency. Without `DATA_BUCKET`, `archive_raw_payloads` fails with a clear configuration error (ground rule 5). The jobs that buffer keep working, since the buffer never needs S3.

**As built (1 Dec 2026).** Submissions are kept by the 5-minute poll and by onboarding, which also keeps each older page it reads for a long history (subject: the page's file name, such as `CIK0001045810-submissions-001.json`), all when changed. Tickers onboarded before this layer have no raw copies of their history, and it is not fetched again. A Form 4 whose XML is fetched but can't be parsed is still kept, since that is when the copy is most useful. Massive's URL is stored without the API key. An object that already holds items that aren't pending (say, after a database restore) is left alone: the pending rows go into the next part and the run ends failed, so the alarm fires but the buffer still drains.

## Consequences

- **Small and cheap.** About 0.5 MB a trading day of gzipped grouped bars; company facts and submissions only when a company files; Form 4s and 10-Ks a few a day; a year of watchlist news in the tens of MB. Under 1 GB a year in S3 Standard: cents a month, and a few hundred PUTs a day.
- **Postgres holds at most a few hours of bodies**, and an S3 outage only lets the buffer grow. Each failed archive run raises the existing `task_run_failed` alarm.
- **Raw history starts at deploy.** Filings stored before then have no raw copy and are not fetched again for it. The two-year bar history Massive still serves can be archived later by a one-off run, if wanted.
- **The `archive/` prefix stays as Terraform left it**, unused. The new `raw/` prefix needs no lifecycle rule: nothing expires, and since nothing is overwritten there are no old versions to clean up.
- A later reader (Athena, or a script) can scan one source and date range by key prefix alone.
