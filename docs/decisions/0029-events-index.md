# 0029: One `events` index for filings and news

Status: accepted, 1 Dec 2026 (owner merged #81). Built in M5 week 1.

## Context

Everything the Alerts list shows today is an SEC filing. The list reads `filings`, finds each filing's watchlist companies through `filing_issuers` ([ADR 0007](0007-filing-issuer-links.md)), and takes materiality from those links ([ADR 0008](0008-materiality-rules-v0.md)) and Slack status from `alert_deliveries` ([ADR 0009](0009-slack-notifier.md)).

M5 adds news from Finnhub and press releases from GlobeNewswire or company feeds (week 2), and a daily digest (week 1, [ADR 0031](0031-daily-digest.md)). Those need one place to ask "what happened to the watchlist, and when did we know", whatever the source. Each source has its own shape: a filing has an accession number, items and an acceptance time; a news story has a provider ID, a headline and a publish time that may be imprecise. Folding them into one wide table would leave most columns empty for every row and would mean rewriting `filings`, which the SEC poll, classification, delivery, the detail page and the 10-K work all read.

The PRD sets two limits. `filings` stays as it is. And `events` holds **watchlist events only**: market-wide research data (`market_8k_filings`, the insider datasets, market bars) stays in its own tables, so it never floods the Alerts list.

## Decision

**`events` is an index, not a copy.** One row says "this item, from this source, concerns this ticker, and became public at this time". The item's details stay in its source table, and `payload_ref` points there.

```sql
CREATE TABLE events (
  id              BIGSERIAL PRIMARY KEY,
  source          TEXT NOT NULL,          -- 'sec', later 'finnhub', 'globenewswire', 'ir_feed'
  event_type      TEXT NOT NULL,          -- 'sec_filing', later 'press_release', 'news'
  payload_ref     TEXT NOT NULL,          -- the key in the source's table: an accession number, a story ID
  ticker          TEXT NOT NULL,          -- the watchlist symbol when the link was made
  link_confidence NUMERIC(3, 2) NOT NULL, -- 0 to 1; 1.00 when the source itself names the company
  published_at    TIMESTAMPTZ NOT NULL,   -- the source's own time: EDGAR acceptance, the feed's publish time
  first_seen_at   TIMESTAMPTZ NOT NULL,   -- when SentinelStream first stored it
  known_at        TIMESTAMPTZ NOT NULL,   -- when it became public, for point-in-time reads (ground rule 2)
  is_backfill     BOOLEAN NOT NULL,       -- loaded as history: never pushed, never in the digest
  task_run_id     BIGINT REFERENCES task_runs (id) ON DELETE SET NULL, -- as in filing_issuers
  created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (source, payload_ref, ticker)
);
CREATE INDEX idx_events_known_at ON events (known_at DESC, id DESC);
CREATE INDEX idx_events_ticker_known_at ON events (ticker, known_at DESC);
CREATE INDEX idx_events_first_seen_at ON events (first_seen_at);
```

**One row per item and ticker**, like `filing_issuers`. A filing listed under two watchlist companies, or a story about two of them, is two rows. The Alerts list groups them back into one line per item, as it does now. Materiality stays per link in the source's own tables (`filing_issuers` for filings, and the news table for news in week 2), because the rules differ by source.

**For SEC filings:**

| Column | Value |
| --- | --- |
| `source`, `event_type` | `sec`, `sec_filing` |
| `payload_ref` | the accession number |
| `ticker` | the watchlist symbol for the link's CIK: an active watchlist symbol first, as the list chooses today |
| `link_confidence` | 1.00: EDGAR lists the filing under that company |
| `published_at`, `known_at` | `filings.accepted_at` |
| `first_seen_at`, `is_backfill` | the link's own, from `filing_issuers` |

The SEC poll writes the `filing_issuers` link and its event **in the same transaction**, with `ON CONFLICT (source, payload_ref, ticker) DO NOTHING`, so a rerun is safe (ground rule 3) and the two never disagree. A link with no watchlist symbol (a CIK whose instrument has no ticker) gets no event; the list shows those with a dash today, and prod has none (checked 1 Dec: 0 of 4,673 links). A forward migration creates `events` and fills it from the existing links.

**Times.** `published_at` is what the source says. `known_at` is when the item became public, and is what point-in-time code filters on. For filings both are the EDGAR acceptance time. For news, the week-2 ADR decides how to set `known_at` when a feed's publish time is missing or coarse. `first_seen_at` is ours, and is what the digest's "since the last digest" window and the detection delay use.

**The Alerts list reads `events`.** `GET /api/filings` keeps its response shape, and picks the page from `events` instead of `filings`:

- the page is the newest items by `known_at`, grouped by `(source, payload_ref)`; ties in `known_at` go to the item's first event id, which follows `filings.id` because the migration and the poll add events in filing order, so filings accepted in the same second keep their order;
- the ticker filter becomes `events.ticker = ANY(...)`;
- the materiality, description, Slack and history columns are joined per source, as today;
- in week 2 the endpoint gains a source filter, and the list defaults to SEC filings and press releases.

Alert detail (`/api/filings/{accession}`) stays as it is: it is about one filing.

**Not in `events`:** market-wide research rows, prices and XBRL facts. Base rates never read `events`.

## Consequences

- **The same list before and after.** Week 1 is done when the Alerts list and base rates are unchanged. Base rates don't read `events`, so they can't change. For the list, a test compares every filter against fixtures, and a read-only check on prod runs both the current query and the new one for each filter (all, High, Low, each ticker, each page of the first five) and expects identical results.
- News, press releases and the digest join the list by adding rows, not by changing `filings` or the poll's classification.
- Removing a ticker from the watchlist leaves its events (as it leaves its filings), and they keep their ticker.
- A small table: prod's 4,673 links (4,672 filings, 30 Nov) become 4,673 rows, live filings add about 4 a day, and a year of watchlist news adds tens of thousands.
- Point-in-time research could read `events` through the as-of layer later (`known_at < as_of`). Nothing does in M5, since news base rates are out of scope.
