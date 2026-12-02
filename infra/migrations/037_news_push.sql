-- ============================================================
-- 037_news_push.sql
--
-- Important news to Slack (ADR 0032, step 3a).
--
-- app_settings holds settings the owner changes in the app, read at
-- the moment they matter. news_alerts.enabled is the switch for news
-- in Slack: checked just before each send, so turning it off stops the
-- next message; filing alerts never read it. Pushing starts on.
--
-- news_deliveries is the outbox for news, like alert_deliveries for
-- filings (ADR 0009): one row per story and channel, so a story is
-- sent at most once. A story judged high for a company it is about,
-- live and recent, is queued pending, or skipped with the reason:
--   the switch was off, the company's 3 news alerts for the New York
--   day were used, or it was already old when judged.
-- Turning the switch back on never sends what was skipped.
-- ============================================================

CREATE TABLE app_settings (
  key        TEXT PRIMARY KEY,
  value      JSONB NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_by TEXT
);

INSERT INTO app_settings (key, value) VALUES ('news_alerts', '{"enabled": true}');

CREATE TABLE news_deliveries (
  story_id        BIGINT NOT NULL REFERENCES news_stories (id),
  channel         TEXT NOT NULL,
  ticker          TEXT NOT NULL,
  status          TEXT NOT NULL DEFAULT 'pending',
  attempts        INTEGER NOT NULL DEFAULT 0,
  last_error      TEXT,
  skip_reason     TEXT,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  last_attempt_at TIMESTAMPTZ,
  delivered_at    TIMESTAMPTZ,
  task_run_id     BIGINT REFERENCES task_runs (id) ON DELETE SET NULL,
  PRIMARY KEY (story_id, channel),
  CONSTRAINT ck_news_deliveries_status CHECK (status IN ('pending', 'delivered', 'skipped'))
);

CREATE INDEX idx_news_deliveries_ticker_day ON news_deliveries (ticker, created_at);

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('037_news_push.sql', 37);
