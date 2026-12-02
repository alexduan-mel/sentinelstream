-- ============================================================
-- 036_news_backfill.sql
--
-- A year of each watchlist company's news (ADR 0032, step 4).
-- backfill_news asks Finnhub for one company and one day per request,
-- oldest days first (they are the next to drop out of Finnhub's year),
-- at most 60 requests a run, every 5 minutes, on the default queue.
-- Stored articles are history: never judged, pushed or in the digest.
--
-- news_backfill_days records each company-day asked for, so a rerun
-- asks only for what is missing, and a company added to the watchlist
-- later gets its year the same way:
--   loaded               articles came back
--   empty                none came back
--   possibly_incomplete  240 or more came back, near Finnhub's cap of
--                        about 250 a request, so some may be missing
-- ============================================================

CREATE TABLE news_backfill_days (
  ticker      TEXT NOT NULL,
  day         DATE NOT NULL,
  status      TEXT NOT NULL,
  items       INTEGER NOT NULL,
  new_items   INTEGER NOT NULL,
  fetched_at  TIMESTAMPTZ NOT NULL,
  task_run_id BIGINT REFERENCES task_runs (id) ON DELETE SET NULL,
  PRIMARY KEY (ticker, day),
  CONSTRAINT ck_news_backfill_days_status CHECK (status IN ('loaded', 'empty', 'possibly_incomplete'))
);

INSERT INTO task_definitions
  (task_id, label, job_type, worker_name, purpose, frequency, endpoint,
   trigger_mode, schedule_type, interval_minutes, scheduled_time, schedule_timezone, schedule_days, next_run_at)
VALUES
  ('backfill_news', 'Backfill watchlist news', 'backfill_news', 'news_backfill_worker',
   'Load a year of each watchlist company''s news from Finnhub, one company and day per request, oldest first, as history that is never pushed.',
   'Every 5 minutes', '/api/tasks/backfill_news/run',
   'automatic', 'interval', 5, NULL, 'UTC', 'all', NOW());

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('036_news_backfill.sql', 36);
