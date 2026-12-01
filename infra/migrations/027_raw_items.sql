-- ============================================================
-- 027_raw_items.sql
--
-- Raw payloads kept unchanged (ADR 0030). A job that parses a response
-- into stored facts also inserts the response here, in the same
-- transaction, so a fact never exists without the bytes it came from.
-- archive_raw_payloads then writes each hour's rows to S3 as one
-- gzipped JSON Lines object per source and kind, sets s3_key and drops
-- the body, so Postgres holds only a few hours of bodies.
--
--   source, kind  where it came from: ('sec', 'submissions'), ('sec',
--                 'form4'), ('sec', 'companyfacts'), ('sec', 'tenk'),
--                 ('massive', 'grouped_daily'); news joins in week 2
--   subject       what it is about: a CIK, an accession number, a date
--   sha256, bytes the response body exactly as received
--   body          the body, gzipped; NULL once archived
--   s3_key        raw/{source}/{kind}/{YYYY-MM-DD}/{HH}-{part}.jsonl.gz,
--                 by the UTC hour of fetched_at; set once archived
-- ============================================================

CREATE TABLE raw_items (
  id           BIGSERIAL PRIMARY KEY,
  source       TEXT NOT NULL,
  kind         TEXT NOT NULL,
  subject      TEXT NOT NULL,
  url          TEXT NOT NULL,
  content_type TEXT,
  sha256       TEXT NOT NULL,
  bytes        INTEGER NOT NULL,
  fetched_at   TIMESTAMPTZ NOT NULL,
  body         BYTEA,
  s3_key       TEXT,
  task_run_id  BIGINT REFERENCES task_runs (id) ON DELETE SET NULL,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CONSTRAINT ck_raw_items_sha256 CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_raw_items_body_or_key CHECK ((body IS NULL) <> (s3_key IS NULL))
);

CREATE INDEX idx_raw_items_latest ON raw_items (source, kind, subject, fetched_at DESC);
CREATE INDEX idx_raw_items_pending ON raw_items (id) WHERE s3_key IS NULL;

COMMENT ON TABLE raw_items IS
  'Responses kept unchanged (ADR 0030): buffered here with the facts parsed from them, then archived hourly to S3.';

INSERT INTO task_definitions
  (task_id, label, job_type, worker_name, purpose, frequency, endpoint,
   trigger_mode, schedule_type, interval_minutes, scheduled_time, schedule_timezone, schedule_days, next_run_at)
VALUES
  ('archive_raw_payloads', 'Archive raw payloads', 'archive_raw_payloads', 'raw_archive_worker',
   'Write the raw responses buffered in the last hour to S3, one object per source, kind and hour, and drop them from Postgres.',
   'Every hour', '/api/tasks/archive_raw_payloads/run',
   'automatic', 'interval', 60, NULL, 'UTC', 'all', NOW());

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('027_raw_items.sql', 27);
