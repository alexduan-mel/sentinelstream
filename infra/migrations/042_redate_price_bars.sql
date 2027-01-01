-- ============================================================
-- 042_redate_price_bars.sql
--
-- From 8 Dec 2026 Massive stamps each daily bar at 02:00 UTC on the
-- session's date (it used to be the session's New York midnight,
-- 05:00 UTC). ingest_prices read the stamp in New York time, so
-- every bar since the 7 Dec session was stored one day early (the
-- 7 Dec bar as Sunday 6 Dec), and every daily run failed waiting for
-- a bar it had already filed under the day before.
--
-- The code now dates a bar by the stamp's UTC date, right for both
-- stamps. This deletes the rows whose date disagrees with their own
-- stamp, and runs ingest_prices straight after the deploy: each
-- instrument's newest bar is then 4 Dec, so the run fetches 5 Dec
-- onward again. No journal entry was checked against these rows.
-- ============================================================

DELETE FROM price_bars
WHERE provider = 'massive'
  AND raw_payload -> 'aggregate' ? 't'
  AND trading_date <> (to_timestamp((raw_payload -> 'aggregate' ->> 't')::bigint / 1000.0) AT TIME ZONE 'UTC')::date;

UPDATE task_definitions SET next_run_at = NOW(), updated_at = NOW() WHERE task_id = 'ingest_prices';

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('042_redate_price_bars.sql', 42);
