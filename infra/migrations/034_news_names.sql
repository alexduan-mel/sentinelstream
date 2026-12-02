-- ============================================================
-- 034_news_names.sql
--
-- Two more names to match in news headlines (ADR 0032). A check on
-- 2 Dec of the 272 stories with no watchlist link found few that named
-- a company only by a product or a person: "Jensen Huang" (6 stories,
-- most about NVIDIA) and "Waymo" (6, Alphabet's unit) were the only
-- ones worth adding. "Musk" matched 8 stories, all about Tesla, xAI
-- or politics, so it stays out. Stories already stored keep their
-- links; new ones use these names.
-- ============================================================

UPDATE instruments SET news_names = news_names || ARRAY['Jensen Huang']
WHERE symbol = 'NVDA' AND NOT 'Jensen Huang' = ANY(news_names);

UPDATE instruments SET news_names = news_names || ARRAY['Waymo']
WHERE symbol = 'GOOGL' AND NOT 'Waymo' = ANY(news_names);

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('034_news_names.sql', 34);
