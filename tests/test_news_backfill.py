"""A year of watchlist news, one company and day per request, as history (ADR 0032, step 4)."""

from __future__ import annotations

from datetime import date, timedelta

import httpx
import pytest

from ingestion import news_backfill
from ingestion.finnhub_client import FinnhubClient
from ingestion.http import Pacer
from ingestion.news_backfill import backfill_news, wanted_days
from orchestration.task_runs import TaskRun, enqueue_run
from tests.test_news import KEY, NOW, _item, _rows, _watch

TODAY = NOW.date()  # 1 Dec 2026, 17:00 in New York


class FakeDaily:
    """Finnhub answering per company and day; a day it has nothing for returns no articles."""

    def __init__(self, news: dict[tuple[str, date], list[dict]] | None = None) -> None:
        self.news = news or {}
        self.failing: set[tuple[str, date]] = set()
        self.asked: list[tuple[str, date]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        symbol = request.url.params["symbol"]
        day = date.fromisoformat(request.url.params["from"])
        assert request.url.params["to"] == request.url.params["from"]  # one day per request
        self.asked.append((symbol, day))
        if (symbol, day) in self.failing:
            return httpx.Response(500, text="boom")
        return httpx.Response(200, json=self.news.get((symbol, day), []))

    def client(self) -> FinnhubClient:
        return FinnhubClient(KEY, transport=httpx.MockTransport(self.handler), pacer=Pacer(0), base_delay=0)


def _run(conn, **payload) -> TaskRun:
    run_id = enqueue_run(conn, "backfill_news", trigger_source="test", run_mode="scheduled", requested_by="pytest")
    conn.commit()
    return TaskRun(run_id, "backfill_news", "t", "test", "scheduled", "pytest", [], None, False, payload)


def _days(conn) -> list[tuple]:
    return _rows(conn, "SELECT ticker, day, status, items FROM news_backfill_days ORDER BY day, ticker")


@pytest.fixture
def short_year(monkeypatch):
    """Three days of history (29 Nov back to 27 Nov) instead of a year, to keep tests small."""
    monkeypatch.setattr(news_backfill, "HISTORY_DAYS", 4)
    return [TODAY - timedelta(days=n) for n in (4, 3, 2)]


def test_the_window_is_a_year_up_to_the_day_before_yesterday() -> None:
    days = wanted_days(TODAY)
    assert days[0] == date(2025, 12, 1) and days[-1] == date(2026, 11, 29)
    assert len(days) == 364 and days == sorted(days)


def test_days_go_oldest_first_across_companies_and_stop_at_the_cap(connect_app_db, short_year) -> None:
    conn = connect_app_db()
    _watch(conn, "NBIS", "NVDA")
    first = short_year[0]
    fake = FakeDaily({("NBIS", first): [_item(1, "Nebius signs a deal", f"{first}T15:00:00+00:00")]})

    result = backfill_news(_run(conn, max_requests=3), conn, finnhub=fake.client(), now=NOW)

    assert fake.asked == [("NBIS", first), ("NVDA", first), ("NBIS", short_year[1])]
    assert result.status == "succeeded" and result.meta["remaining"] == 3
    assert _days(conn) == [
        ("NBIS", first, "loaded", 1),
        ("NVDA", first, "empty", 0),
        ("NBIS", short_year[1], "empty", 0),
    ]
    # Stored as history, with its event, like a poll's history.
    assert _rows(conn, "SELECT is_backfill FROM news_items") == [(True,)]
    assert _rows(conn, "SELECT source, ticker, is_backfill FROM events") == [("finnhub", "NBIS", True)]


def test_a_rerun_asks_only_for_what_is_missing_and_a_new_company_gets_its_year(connect_app_db, short_year) -> None:
    conn = connect_app_db()
    _watch(conn, "NBIS")
    fake = FakeDaily()
    backfill_news(_run(conn), conn, finnhub=fake.client(), now=NOW)
    assert fake.asked == [("NBIS", day) for day in short_year]

    complete = backfill_news(_run(conn), conn, finnhub=fake.client(), now=NOW)
    assert complete.meta["message"] == "already_complete" and len(fake.asked) == 3

    _watch(conn, "NVDA")  # added to the watchlist later
    backfill_news(_run(conn), conn, finnhub=fake.client(), now=NOW)
    assert fake.asked[3:] == [("NVDA", day) for day in short_year]


def test_a_day_near_the_cap_is_flagged(connect_app_db, short_year) -> None:
    conn = connect_app_db()
    _watch(conn, "NVDA")
    first = short_year[0]
    busy = [_item(n, f"Nvidia story number {n}", f"{first}T12:{n % 60:02d}:00+00:00") for n in range(1, 241)]

    result = backfill_news(
        _run(conn, max_requests=1), conn, finnhub=FakeDaily({("NVDA", first): busy}).client(), now=NOW
    )

    assert _days(conn) == [("NVDA", first, "possibly_incomplete", 240)]
    assert result.meta["possibly_incomplete"] == [f"NVDA {first} (240)"]


def test_an_error_stops_the_run(connect_app_db, short_year) -> None:
    conn = connect_app_db()
    _watch(conn, "NBIS")
    fake = FakeDaily()
    fake.failing.add(("NBIS", short_year[1]))

    partial = backfill_news(_run(conn), conn, finnhub=fake.client(), now=NOW)
    assert partial.status == "partial" and "HTTP 500" in partial.error_message
    assert [row[1] for row in _days(conn)] == [short_year[0]]  # stopped at the failing day

    failed = backfill_news(_run(conn), conn, finnhub=fake.client(), now=NOW)
    assert failed.status == "failed"


def test_max_requests_must_be_positive(connect_app_db) -> None:
    conn = connect_app_db()
    with pytest.raises(ValueError, match="max_requests"):
        backfill_news(_run(conn, max_requests=0), conn, finnhub=FakeDaily().client(), now=NOW)
