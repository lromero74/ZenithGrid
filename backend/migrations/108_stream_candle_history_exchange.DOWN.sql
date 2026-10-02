-- ============================================================================
-- REVERSE of backend/migrations/108_stream_candle_history_exchange.py
-- *** NEVER RUN — DOCUMENTED ROLLBACK PLAN ONLY ***
--
-- This file is NOT executed by update.py (only *.py files run) and MUST NOT
-- be executed by hand against any live database. It exists so a reviewer can
-- see the exact inverse of migration 108 during the deploy window.
--
-- VALID ONLY WHILE A SINGLE EXCHANGE EXISTS. After a second venue writes to
-- trading.stream_candle_history, collapsing the key back to
-- (product_id, timeframe, start) would merge two venues' closes into one row
-- and DESTROY data. The precondition block below aborts unless exactly one
-- distinct exchange ('coinbase') is present — but DO NOT rely on it: confirm
-- by inspection (hand-deploy note) before even thinking about running this.
--
-- Rollback plan (PostgreSQL), only if migration 108 itself failed partway
-- AND no new code has written multi-exchange rows:
--   1. pg_dump the table first.
--   2. Stop the app.
--   3. Run the statements below in order.
--   4. Restart on the PRE-108 code (old PK, no exchange column).
-- ============================================================================

-- Precondition: abort unless the table holds a single exchange.
DO $$
BEGIN
    IF (SELECT count(DISTINCT exchange) FROM trading.stream_candle_history) <> 1
        OR (SELECT min(exchange) FROM trading.stream_candle_history) <> 'coinbase' THEN
        RAISE EXCEPTION 'reverse 108 refused: table holds more than the single coinbase exchange';
    END IF;
END
$$;

BEGIN;
ALTER TABLE trading.stream_candle_history DROP CONSTRAINT stream_candle_history_pkey;
ALTER TABLE trading.stream_candle_history DROP COLUMN exchange;
ALTER TABLE trading.stream_candle_history
    ADD CONSTRAINT stream_candle_history_pkey PRIMARY KEY (product_id, timeframe, start);
CREATE INDEX IF NOT EXISTS ix_stream_candle_history_series_start
    ON trading.stream_candle_history (product_id, timeframe, start);
CREATE INDEX IF NOT EXISTS ix_stream_candle_history_updated_at
    ON trading.stream_candle_history (updated_at);
COMMIT;

-- SQLite (dev) note: no in-place reverse exists. Restore trading.db from the
-- pre-deploy backup, then restart on pre-108 code. Fresh installs never need
-- this: they build the pre-108 shape from the old models via create_all.
