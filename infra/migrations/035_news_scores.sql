-- ============================================================
-- 035_news_scores.sql
--
-- How important each live news story is (ADR 0032, step 2). A story is
-- judged once per company it is about (link confidence 1.00), never
-- when it is backfill. Claude Haiku judges it; when Claude can't (no
-- key, an error, a timeout, an answer that fails the checks, or the
-- day's limit), keyword rules do, and the row says why.
--
-- Scores are a recomputable layer: each row names its scorer and the
-- version of the prompt or rules, so a new version can score stored
-- stories again from their kept text. The story's current score is
-- its newest row.
--
-- claude_called counts towards NEWS_SCORING_DAILY_LIMIT (New York
-- day), whether or not the answer was kept.
-- ============================================================

CREATE TABLE news_scores (
  id              BIGSERIAL PRIMARY KEY,
  story_id        BIGINT NOT NULL REFERENCES news_stories (id),
  ticker          TEXT NOT NULL,
  scorer          TEXT NOT NULL,
  version         INTEGER NOT NULL,
  about_company   BOOLEAN NOT NULL,
  event_type      TEXT NOT NULL,
  importance      TEXT NOT NULL,
  reason          TEXT NOT NULL,
  evidence        TEXT,
  fallback_reason TEXT,
  claude_called   BOOLEAN NOT NULL DEFAULT FALSE,
  model           TEXT,
  request_id      TEXT,
  input_tokens    INTEGER,
  output_tokens   INTEGER,
  scored_at       TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
  task_run_id     BIGINT REFERENCES task_runs (id) ON DELETE SET NULL,
  UNIQUE (story_id, ticker, scorer, version),
  CONSTRAINT ck_news_scores_importance CHECK (importance IN ('high', 'medium', 'low')),
  CONSTRAINT ck_news_scores_scorer CHECK (scorer IN ('claude', 'rules'))
);

CREATE INDEX idx_news_scores_story ON news_scores (story_id, scored_at DESC);
CREATE INDEX idx_news_scores_called ON news_scores (scored_at) WHERE claude_called;

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('035_news_scores.sql', 35);
