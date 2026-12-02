-- ============================================================
-- 039_market_bars_check.sql
--
-- A daily check that market-wide bars are stored for every trading day
-- (M5 week 4). Massive's free plan serves two years and drops the
-- oldest day each day, so a day not stored before it drops out is lost
-- for good; history grows past two years only if every day is kept.
--
-- check_market_bars runs at 08:00 New York time every day, on the
-- research queue (it reads only our own tables). It fails, raising the
-- task_run_failed alarm and the digest's "Other jobs that failed" line,
-- when a trading day from the first stored one through the latest
-- published session has no row in market_bar_days, or when a loaded
-- day has less than half the usual number of symbols.
-- ============================================================

INSERT INTO task_definitions
  (task_id, label, job_type, worker_name, purpose, frequency, endpoint,
   trigger_mode, schedule_type, interval_minutes, scheduled_time, schedule_timezone, schedule_days, next_run_at,
   queue)
VALUES
  ('check_market_bars', 'Check market-wide bars', 'check_market_bars', 'market_bars_check_worker',
   'Check that market-wide bars are stored for every trading day, so history keeps growing past the price plan''s two-year window; fail loudly on a gap or a partial day.',
   'Daily 08:00 ET', '/api/tasks/check_market_bars/run',
   'automatic', 'daily_time', NULL, '08:00', 'America/New_York', 'all', NULL, 'research');

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('039_market_bars_check.sql', 39);
