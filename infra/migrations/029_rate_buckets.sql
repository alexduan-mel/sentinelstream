-- ============================================================
-- 029_rate_buckets.sql
--
-- Rate limits shared through Postgres (ADR 0019, step 1). One token
-- bucket per data provider. Every process (api, workers, CLI) takes a
-- token from the provider's row before every request, retries included,
-- so the limit holds however many processes call that provider.
--
-- The refill is lazy: each take works out what has grown back since
-- updated_at (elapsed seconds x refill_per_second, capped at capacity)
-- and saves the result. tokens keeps its fraction, the refill earned
-- but not yet a whole token. Times come from the database clock, so
-- every process uses the same one.
--
-- blocked_until is a shared Retry-After: a backoff in one process
-- holds off every process.
--
-- A bucket can't exceed the provider's limit in any window if
-- capacity + refill_per_second x window <= limit:
--   sec       5 + 5 x 1 s        = 10 in any second  (SEC: 10 a second)
--   massive   1 + 1/12.5 x 60 s  = 5.8, so 5 a minute (free plan: 5 a minute)
--   finnhub   1 + 59/60 x 60 s   = 60 in any minute   (free plan: 60 a minute)
-- The finnhub row is used from M5 week 2, when news polling starts.
-- A plan change is a new migration that updates the row.
-- ============================================================

CREATE TABLE rate_buckets (
  name              TEXT PRIMARY KEY,
  capacity          DOUBLE PRECISION NOT NULL CHECK (capacity >= 1),
  refill_per_second DOUBLE PRECISION NOT NULL CHECK (refill_per_second > 0),
  tokens            DOUBLE PRECISION NOT NULL,
  updated_at        TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
  blocked_until     TIMESTAMPTZ NOT NULL DEFAULT 'epoch'
);

INSERT INTO rate_buckets (name, capacity, refill_per_second, tokens) VALUES
  ('sec',     5, 5,              5),
  ('massive', 1, 1 / 12.5,       1),
  ('finnhub', 1, 59 / 60.0,      1);

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('029_rate_buckets.sql', 29);
