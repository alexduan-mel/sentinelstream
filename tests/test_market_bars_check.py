"""The daily check that market-wide bars are stored for every trading day (M5 week 4)."""

from __future__ import annotations

from datetime import UTC, date, datetime

from ingestion.market_bars import trading_days
from ingestion.market_bars_check import check_market_bars
from orchestration.task_runs import TaskRun, enqueue_run

NOW = datetime(2026, 12, 3, 13, 0, tzinfo=UTC)  # 08:00 Thursday in New York; latest published: Wed 2 Dec


def _run(conn) -> TaskRun:
    run_id = enqueue_run(conn, "check_market_bars", trigger_source="test", run_mode="scheduled", requested_by="t")
    conn.commit()
    return TaskRun(run_id, "check_market_bars", "t", "test", "scheduled", "t", [], None, False, {})


def _store(conn, days: list[date], *, status: str = "loaded", symbols: int = 12_000) -> None:
    with conn.cursor() as cursor:
        for day in days:
            cursor.execute(
                "INSERT INTO market_bar_days (trading_date, status, symbol_count) VALUES (%s, %s, %s)",
                (day, status, symbols),
            )
    conn.commit()


def test_every_day_stored_passes(connect_app_db) -> None:
    conn = connect_app_db()
    _store(conn, [date(2024, 12, 2), date(2024, 12, 3)], status="unavailable", symbols=0)
    _store(conn, trading_days(date(2024, 12, 4), date(2026, 12, 2)))

    result = check_market_bars(_run(conn), conn, now=NOW)

    assert result.status == "succeeded" and result.error_message is None
    assert result.meta["first"] == "2024-12-02" and result.meta["latest"] == "2026-12-02"
    assert result.meta["missing"] == [] and result.meta["history_years"] == 2.0


def test_a_missing_day_fails_and_one_about_to_drop_out_is_called_urgent(connect_app_db) -> None:
    conn = connect_app_db()
    days = trading_days(date(2024, 12, 3), date(2026, 12, 2))
    gaps = {date(2024, 12, 10), date(2026, 6, 15)}  # one near the plan's edge, one mid-way
    _store(conn, [day for day in days if day not in gaps])

    result = check_market_bars(_run(conn), conn, now=NOW)

    assert result.status == "failed"
    assert result.meta["missing"] == ["2024-12-10", "2026-06-15"]
    assert result.meta["at_risk"] == ["2024-12-10"]  # the plan keeps days from 3 Dec 2024
    assert result.error_message == (
        "2 trading day(s) with no market-wide bars: 2024-12-10, 2026-06-15; "
        "1 of them drop out of the price plan within 30 days (it keeps days from 2024-12-03)"
    )


def test_the_latest_session_must_be_stored_by_morning(connect_app_db) -> None:
    conn = connect_app_db()
    _store(conn, trading_days(date(2026, 11, 2), date(2026, 12, 1)))  # Wednesday 2 Dec is missing

    result = check_market_bars(_run(conn), conn, now=NOW)

    assert result.status == "failed" and result.meta["missing"] == ["2026-12-02"]


def test_a_partial_day_is_flagged(connect_app_db) -> None:
    conn = connect_app_db()
    days = trading_days(date(2026, 11, 2), date(2026, 12, 2))
    _store(conn, days[:-3])
    _store(conn, [days[-3]], symbols=4_100)
    _store(conn, days[-2:])

    result = check_market_bars(_run(conn), conn, now=NOW)

    assert result.status == "failed"
    assert result.meta["partial"] == [f"{days[-3]} (4100 symbols)"]
    assert "1 day(s) look partial" in result.error_message


def test_nothing_stored_fails_clearly(connect_app_db) -> None:
    conn = connect_app_db()
    result = check_market_bars(_run(conn), conn, now=NOW)
    assert result.status == "failed" and result.error_message == "no market-wide bars are stored yet"
