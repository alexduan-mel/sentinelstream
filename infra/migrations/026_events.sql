-- ============================================================
-- 026_events.sql
--
-- One index of what happened to the watchlist, whatever the source
-- (ADR 0029). A row says "this item, from this source, concerns this
-- ticker, and became public at this time"; the item itself stays in its
-- source table, and payload_ref is its key there (an accession number
-- for SEC filings, a story ID for news from week 2).
--
-- One row per item and ticker, like filing_issuers. Watchlist events
-- only: market-wide research tables (market_8k_filings, market bars,
-- the insider datasets) stay separate and never get rows here.
--
-- Times: published_at is the source's own time and known_at is when the
-- item became public, which point-in-time code filters on; for a filing
-- both are EDGAR's acceptance time. first_seen_at is when SentinelStream
-- first stored the link, which the digest window uses.
--
-- is_backfill: loaded as history, so never pushed and never in the
-- digest.
--
-- Existing filing links each get their event here. The ticker is the one
-- the Alerts list shows for the link's CIK: an active watchlist symbol
-- first, then any other. A link whose CIK has no instrument gets none
-- (prod had none on 1 Dec 2026). Rows are added in filing order, so ids
-- follow filings.id and break ties in acceptance time the same way.
-- ============================================================

CREATE TABLE events (
  id              BIGSERIAL PRIMARY KEY,
  source          TEXT NOT NULL,
  event_type      TEXT NOT NULL,
  payload_ref     TEXT NOT NULL,
  ticker          TEXT NOT NULL,
  link_confidence NUMERIC(3, 2) NOT NULL,
  published_at    TIMESTAMPTZ NOT NULL,
  first_seen_at   TIMESTAMPTZ NOT NULL,
  known_at        TIMESTAMPTZ NOT NULL,
  is_backfill     BOOLEAN NOT NULL,
  task_run_id     BIGINT REFERENCES task_runs (id) ON DELETE SET NULL,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT uq_events_item_ticker UNIQUE (source, payload_ref, ticker),
  CONSTRAINT ck_events_link_confidence CHECK (link_confidence BETWEEN 0 AND 1)
);

CREATE INDEX idx_events_known_at ON events (known_at DESC, id DESC);
CREATE INDEX idx_events_ticker_known_at ON events (ticker, known_at DESC);
CREATE INDEX idx_events_first_seen_at ON events (first_seen_at);

INSERT INTO events (source, event_type, payload_ref, ticker, link_confidence, published_at, first_seen_at,
                    known_at, is_backfill, task_run_id)
SELECT 'sec', 'sec_filing', l.accession_no, ticker.symbol, 1.00, f.accepted_at, l.first_seen_at,
       f.accepted_at, l.is_backfill, l.task_run_id
FROM filing_issuers l
JOIN filings f ON f.accession_no = l.accession_no
CROSS JOIN LATERAL (
  SELECT symbol FROM instruments i
  WHERE i.cik = l.cik
  ORDER BY (i.active AND i.role = 'watchlist') DESC, i.symbol
  LIMIT 1
) ticker
ORDER BY f.id, l.cik;

-- Statistics now, so the Alerts list is planned well from the first request
-- rather than after autovacuum gets to the new table.
ANALYZE events;

COMMENT ON TABLE events IS
  'Watchlist events from every source, one row per item and ticker (ADR 0029). An index: details stay in the source table named by source and payload_ref.';

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('026_events.sql', 26);
