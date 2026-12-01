-- ============================================================
-- 031_alert_worker.sql
--
-- A worker only for alerts (ADR 0019, step 2). A third queue, 'alerts',
-- served by the new alert-worker service, so the 5-minute SEC poll never
-- waits behind a long run on 'default' (prices, market-wide bars,
-- splits, insider datasets, market-wide 8-Ks, onboarding).
--
-- Two tasks move to it:
--   ingest_sec_filings  the poll: EDGAR, classification, Slack alerts
--   send_daily_digest   the 17:30 New York digest (ADR 0031), added
--                       after ADR 0019 was written. It is short (a few
--                       queries and one Slack message) and is the only
--                       other task that sends to Slack, so every Slack
--                       message comes from one process and its per-process
--                       pacer holds; the digest is also never late behind
--                       a backfill.
--
-- Rolling back to an image older than this one leaves both tasks on a
-- queue that image's workers never claim. Move them back first:
--   UPDATE task_definitions SET queue = 'default'
--   WHERE task_id IN ('ingest_sec_filings', 'send_daily_digest');
-- ============================================================

ALTER TABLE task_definitions
  DROP CONSTRAINT ck_task_definitions_queue,
  ADD CONSTRAINT ck_task_definitions_queue CHECK (queue IN ('default', 'research', 'alerts'));

UPDATE task_definitions
SET queue = 'alerts'
WHERE task_id IN ('ingest_sec_filings', 'send_daily_digest');

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('031_alert_worker.sql', 31);
