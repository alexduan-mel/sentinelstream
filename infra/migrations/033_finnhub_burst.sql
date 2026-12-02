-- ============================================================
-- 033_finnhub_burst.sql
--
-- Let the news poll's requests go out together (ADR 0032). With one
-- token and 49 a minute, ingest_news's request per ticker went out
-- about 1.2 s apart, so a run held the alerts queue for 7.4 s on
-- prod (2 Dec, 7 tickers) and would near its 30 s budget at about 25
-- tickers.
--
-- A burst of 10 with 40 a minute keeps the same ceiling, under the
-- free plan's 60 a minute with the margin owner asked for:
--   finnhub   10 + 40/60 x 60 s = 50 in any minute  (free plan: 60 a minute)
-- and far under Finnhub's 30 a second. The year's backfill slows from
-- about 45 to about 55 minutes in all.
--
-- The bucket starts full, so the next poll runs at once.
-- ============================================================

UPDATE rate_buckets
SET capacity = 10, refill_per_second = 40 / 60.0, tokens = 10
WHERE name = 'finnhub';

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('033_finnhub_burst.sql', 33);
