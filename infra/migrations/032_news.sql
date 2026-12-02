-- ============================================================
-- 032_news.sql
--
-- Watchlist news from Finnhub (ADR 0032, step 1: fetch and store).
--
--   news_items    one row per Finnhub article, keyed by Finnhub's id; an
--                 article returned for two tickers is one row
--   news_stories  near-identical articles (SimHash within 3 bits, 48 h)
--                 grouped into one story
--   news_links    a story's link to a watchlist ticker, with a confidence
--                 and how it was found; Finnhub's `related` is not used
--   events        one row per story and linked ticker (ADR 0029):
--                 source 'finnhub', event_type 'news', payload_ref = the
--                 story's id
--
-- Times: published_at is Finnhub's datetime. known_at is the earlier of
-- that and first_seen_at; a midnight-UTC time is a date without a time,
-- so a live item is known when first seen and a backfilled one at the
-- end of that day (late, never early).
--
-- instruments.news_names lists the names a headline may use for the
-- company; NULL means "derive from instruments.name".
--
-- ingest_news runs every 5 minutes on the alerts queue. A ticker's first
-- poll stores what it finds as backfill, as the SEC poll does.
-- ============================================================

ALTER TABLE instruments ADD COLUMN news_names TEXT[];

UPDATE instruments SET news_names = v.names
FROM (VALUES
  ('NVDA', ARRAY['NVIDIA']),
  ('AMZN', ARRAY['Amazon', 'AWS', 'Amazon Web Services']),
  ('GOOGL', ARRAY['Alphabet', 'Google']),
  ('NBIS', ARRAY['Nebius']),
  ('SPCX', ARRAY['SpaceX', 'Space Exploration Technologies']),
  ('ANT', ARRAY['Anthropic'])
) AS v (symbol, names)
WHERE instruments.symbol = v.symbol;

CREATE TABLE news_stories (
  id                 BIGSERIAL PRIMARY KEY,
  simhash            BIGINT NOT NULL,
  headline           TEXT NOT NULL,
  first_published_at TIMESTAMPTZ NOT NULL,
  first_seen_at      TIMESTAMPTZ NOT NULL,
  known_at           TIMESTAMPTZ NOT NULL,
  item_count         INTEGER NOT NULL DEFAULT 1,
  outlet_count       INTEGER NOT NULL DEFAULT 1,
  is_backfill        BOOLEAN NOT NULL,
  task_run_id        BIGINT REFERENCES task_runs (id) ON DELETE SET NULL,
  created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_news_stories_published ON news_stories (first_published_at);

CREATE TABLE news_items (
  id                BIGSERIAL PRIMARY KEY,
  provider          TEXT NOT NULL,
  provider_id       TEXT NOT NULL,
  story_id          BIGINT NOT NULL REFERENCES news_stories (id),
  requested_symbols TEXT[] NOT NULL,
  headline          TEXT NOT NULL,
  summary           TEXT,
  outlet            TEXT,
  category          TEXT,
  url               TEXT,
  published_at      TIMESTAMPTZ NOT NULL,
  time_precision    TEXT NOT NULL,
  first_seen_at     TIMESTAMPTZ NOT NULL,
  known_at          TIMESTAMPTZ NOT NULL,
  simhash           BIGINT NOT NULL,
  is_backfill       BOOLEAN NOT NULL,
  raw_item_id       BIGINT REFERENCES raw_items (id) ON DELETE SET NULL,
  task_run_id       BIGINT REFERENCES task_runs (id) ON DELETE SET NULL,
  created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (provider, provider_id),
  CONSTRAINT ck_news_items_precision CHECK (time_precision IN ('second', 'minute', 'date')),
  CONSTRAINT ck_news_items_known CHECK (known_at <= first_seen_at OR time_precision = 'date')
);

CREATE INDEX idx_news_items_story ON news_items (story_id);
CREATE INDEX idx_news_items_symbols ON news_items USING GIN (requested_symbols);

CREATE TABLE news_links (
  story_id        BIGINT NOT NULL REFERENCES news_stories (id),
  ticker          TEXT NOT NULL,
  link_confidence NUMERIC(3, 2) NOT NULL,
  method          TEXT NOT NULL,
  first_seen_at   TIMESTAMPTZ NOT NULL,
  task_run_id     BIGINT REFERENCES task_runs (id) ON DELETE SET NULL,
  PRIMARY KEY (story_id, ticker),
  CONSTRAINT ck_news_links_confidence CHECK (link_confidence > 0 AND link_confidence <= 1),
  CONSTRAINT ck_news_links_method CHECK (method IN ('headline_start', 'cashtag', 'headline', 'summary'))
);

CREATE INDEX idx_news_links_ticker ON news_links (ticker);

INSERT INTO task_definitions
  (task_id, label, job_type, worker_name, purpose, frequency, endpoint,
   trigger_mode, schedule_type, interval_minutes, scheduled_time, schedule_timezone, schedule_days, next_run_at,
   queue)
VALUES
  ('ingest_news', 'Ingest watchlist news', 'ingest_news', 'news_worker',
   'Fetch the watchlist''s news from Finnhub, group copies of one article into a story, link each story to the watchlist companies it is about, and add it to events.',
   'Every 5 minutes', '/api/tasks/ingest_news/run',
   'automatic', 'interval', 5, NULL, 'UTC', 'all', NOW(), 'alerts');

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('032_news.sql', 32);
