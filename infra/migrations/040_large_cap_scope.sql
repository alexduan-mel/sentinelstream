-- ============================================================
-- 040_large_cap_scope.sql
--
-- A third base-rate scope, 'large' (ADR 0034): past events at companies
-- that traded like one of the 500 most traded US stocks in the 20
-- sessions before entry, beside 'market' and 'sic2:NN'. The daily run
-- (compute_base_rates) stores it for every kind of event; an alert on
-- a company that is large now shows it first.
-- ============================================================

ALTER TABLE base_rates
  DROP CONSTRAINT ck_base_rates_scope,
  ADD CONSTRAINT ck_base_rates_scope CHECK (scope IN ('market', 'large') OR scope ~ '^sic2:[0-9]{2}$');

INSERT INTO schema_migrations (migration_name, sequence_number)
VALUES ('040_large_cap_scope.sql', 40);
