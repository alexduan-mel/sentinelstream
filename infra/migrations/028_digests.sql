-- ============================================================
-- 028_digests.sql
--
-- The daily digest (ADR 0031): one Slack message at 17:30 New York
-- time every day, sent even when quiet. It covers every event first seen
-- since the last digest delivered, never backfilled ones, plus the SEC
-- poll's runs, so a quiet channel says "nothing happened" rather than
-- leaving it unclear whether the poller stopped.
--
-- digests is the outbox, one row per New York date, like
-- alert_deliveries: a run for a date already delivered ends skipped, so
-- a rerun never sends a second digest. A failed send leaves the row
-- pending with its error. message is what was (or will be) sent.
--
-- The task starts with no next_run_at, so the scheduler sets it to the
-- next 17:30 rather than sending one at deploy time.
-- ============================================================

CREATE TABLE digests (
  digest_date  DATE PRIMARY KEY,
  window_start TIMESTAMPTZ NOT NULL,
  window_end   TIMESTAMPTZ NOT NULL,
  status       TEXT NOT NULL,
  attempts     INTEGER NOT NULL DEFAULT 0,
  last_error   TEXT,
  delivered_at TIMESTAMPTZ,
  message      JSONB NOT NULL,
  task_run_id  BIGINT REFERENCES task_runs (id) ON DELETE SET NULL,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT ck_digests_status CHECK (status IN ('pending', 'delivered')),
  CONSTRAINT ck_digests_delivered CHECK ((status = 'delivered') = (delivered_at IS NOT NULL)),
  CONSTRAINT ck_digests_window CHECK (window_start < window_end)
);

COMMENT ON TABLE digests IS
  'Daily Slack digests (ADR 0031), one per New York date: the window covered, what was sent, and delivery.';

INSERT INTO task_definitions
  (task_id, label, job_type, worker_name, purpose, frequency, endpoint,
   trigger_mode, schedule_type, interval_minutes, scheduled_time, schedule_timezone, schedule_days, next_run_at)
VALUES
  ('send_daily_digest', 'Send daily digest', 'send_daily_digest', 'digest_worker',
   'Send one Slack message a day with the watchlist''s new events since the last digest, the 8-K items 7.01 and 8.01 that were not pushed, and how the SEC poll ran.',
   'Daily 17:30 ET', '/api/tasks/send_daily_digest/run',
   'automatic', 'daily_time', NULL, '17:30', 'America/New_York', 'all', NULL);

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('028_digests.sql', 28);
