-- ============================================================
-- 041_news_follow_ups.sql
--
-- Fewer, better news alerts (ADR 0032, prompt v2, 4 Dec 2026).
--
-- follow_up: Claude's answer to "is this the same development as
-- important news already seen for this company in the last 3 days?".
-- A follow-up is never pushed; it still shows in the app and the
-- digest. NULL for rules and for prompt v1, which did not ask.
--
-- news_current_scores: each story's current score for each company,
-- its newest row. Readers used "the most important row", so a stricter
-- prompt could never lower a story judged high before.
-- ============================================================

ALTER TABLE news_scores ADD COLUMN follow_up BOOLEAN;

CREATE VIEW news_current_scores AS
SELECT DISTINCT ON (story_id, ticker) *
FROM news_scores
ORDER BY story_id, ticker, scored_at DESC, id DESC;

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('041_news_follow_ups.sql', 41);
