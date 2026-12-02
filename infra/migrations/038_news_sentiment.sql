-- ============================================================
-- 038_news_sentiment.sql
--
-- Rules-based sentiment v1 for news (ADR 0033), carried over from the
-- prototype. One row per story and rules version: the label, a score
-- from -1 to 1, a confidence, and the terms that matched, read from the
-- story's first article (headline and summary). A new rules version
-- recomputes every story from the stored text, which is parsed
-- unchanged from the raw payloads (ADR 0030); the old rows stay.
--
-- score_news_sentiment runs every 10 minutes on the research queue and
-- fills stories without a row for the current version, history
-- included, in batches; it calls no provider.
-- ============================================================

CREATE TABLE news_sentiment (
  story_id       BIGINT NOT NULL REFERENCES news_stories (id),
  version        TEXT NOT NULL,
  label          TEXT NOT NULL,
  score          NUMERIC(7, 6) NOT NULL,
  confidence     NUMERIC(7, 6) NOT NULL,
  positive_terms TEXT[] NOT NULL,
  negative_terms TEXT[] NOT NULL,
  computed_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  task_run_id    BIGINT REFERENCES task_runs (id) ON DELETE SET NULL,
  PRIMARY KEY (story_id, version),
  CONSTRAINT ck_news_sentiment_label CHECK (label IN ('positive', 'neutral', 'negative')),
  CONSTRAINT ck_news_sentiment_score CHECK (score BETWEEN -1 AND 1)
);

INSERT INTO task_definitions
  (task_id, label, job_type, worker_name, purpose, frequency, endpoint,
   trigger_mode, schedule_type, interval_minutes, scheduled_time, schedule_timezone, schedule_days, next_run_at,
   queue)
VALUES
  ('score_news_sentiment', 'Score news sentiment', 'score_news_sentiment', 'news_sentiment_worker',
   'Give each news story a rules-based sentiment (positive, neutral or negative, with a score and the words that matched), and recompute every story when the rules change.',
   'Every 10 minutes', '/api/tasks/score_news_sentiment/run',
   'automatic', 'interval', 10, NULL, 'UTC', 'all', NOW(), 'research');

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('038_news_sentiment.sql', 38);
