-- ============================================================
-- 030_rate_bucket_margin.sql
--
-- Keep each rate bucket (029, ADR 0019) about 20-30% under its
-- provider's limit instead of right at it: requests sent evenly can
-- still arrive bunched, and the provider counts on its own clock
-- (owner's decision, 1 Dec 2026).
--
-- A bucket sends at most capacity + refill_per_second x window in any
-- window:
--   sec       2 + 5 x 1 s        = 7 in any second   (SEC: 10 a second)
--   massive   1 + 1/16 x 60 s    = 4.75, so 4 a minute (free plan: 5 a minute)
--   finnhub   1 + 49/60 x 60 s   = 50 in any minute   (free plan: 60 a minute)
--
-- tokens is capped at the new capacity, so nothing saved under the old
-- settings allows a bigger burst.
-- ============================================================

UPDATE rate_buckets AS b
SET capacity          = v.capacity,
    refill_per_second = v.refill_per_second,
    tokens            = LEAST(b.tokens, v.capacity)
FROM (VALUES
  ('sec',     2::double precision, 5::double precision),
  ('massive', 1,                   1 / 16.0),
  ('finnhub', 1,                   49 / 60.0)
) AS v (name, capacity, refill_per_second)
WHERE b.name = v.name;

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('030_rate_bucket_margin.sql', 30);
