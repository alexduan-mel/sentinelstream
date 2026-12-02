"""``backfill_news``: a year of each watchlist company's news, as history (ADR 0032, step 4).

Finnhub's ``company-news`` returns at most about 250 articles a request, newest first, for whole
dates, so a request for a year would get only its last day or two. This task asks for **one company
and one day per request**:

* **Oldest first**, since Finnhub keeps a year and the oldest days are the next to drop out. The
  window is the ``HISTORY_DAYS`` days up to the day before yesterday (New York dates); the 5-minute
  poll covers yesterday and today.
* **At most** ``max_requests`` **a run** (payload, default 60), about 1.5 minutes at the shared
  Finnhub limit, every 5 minutes on the default queue, so the year (about 2,500 requests for 7
  companies) loads in a few hours once. Each company-day asked for is recorded in
  ``news_backfill_days``, so a rerun asks only for what is missing and a company added later gets
  its year the same way.
* **Stored as the poll stores** (``ingestion.news.store_articles``): raw response, items, stories,
  links and events, with ``is_backfill`` set, so nothing here is judged, pushed or in the digest.
* A day with ``CAP_WARNING`` or more articles is recorded ``possibly_incomplete``: Finnhub may have
  cut it off. A Finnhub error stops the run, since the rest would most likely fail the same way; the
  run is ``partial`` if it loaded something first, ``failed`` otherwise.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any

from psycopg2.extensions import connection as Connection

from ingestion.finnhub_client import FinnhubClient, FinnhubError
from ingestion.market_calendar import NEW_YORK
from ingestion.news import PROVIDER, RAW_KIND, store_articles, watch_symbols, watchlist_companies
from ingestion.raw import buffer_raw
from orchestration.task_runs import RunResult, TaskRun

LOGGER = logging.getLogger(__name__)

TASK_ID = "backfill_news"
HISTORY_DAYS = 365
DEFAULT_MAX_REQUESTS = 60
CAP_WARNING = 240


def _max_requests(payload: dict[str, Any]) -> int:
    raw = payload.get("max_requests", DEFAULT_MAX_REQUESTS)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 0
    if value <= 0:
        raise ValueError(f"max_requests must be a positive integer, got {raw!r}")
    return value


def wanted_days(today: date) -> list[date]:
    """The backfill window, oldest first: a year up to the day before yesterday."""
    last = today - timedelta(days=2)
    first = today - timedelta(days=HISTORY_DAYS)
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def _done(conn: Connection, symbols: list[str], first: date) -> set[tuple[str, date]]:
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT ticker, day FROM news_backfill_days WHERE ticker = ANY(%s) AND day >= %s",
            (symbols, first),
        )
        done = {(ticker, day) for ticker, day in cursor.fetchall()}
    conn.commit()
    return done


def backfill_news(
    run: TaskRun, conn: Connection, *, finnhub: FinnhubClient | None = None, now: datetime | None = None
) -> RunResult:
    max_requests = _max_requests(run.payload)
    symbols = watch_symbols(conn, run.tickers)
    meta: dict[str, Any] = {"max_requests": max_requests}
    if not symbols:
        return RunResult(status="succeeded", meta={**meta, "message": "no_watchlist_equities"})

    today = (now or datetime.now(UTC)).astimezone(NEW_YORK).date()
    days = wanted_days(today)
    done = _done(conn, symbols, days[0])
    todo = [(day, symbol) for day in days for symbol in symbols if (symbol, day) not in done]
    meta["remaining"] = len(todo)
    if not todo:
        return RunResult(status="succeeded", meta={**meta, "message": "already_complete"})

    companies = watchlist_companies(conn)
    client = finnhub or FinnhubClient.from_env()
    fetched = inserted = 0
    loaded: list[str] = []
    incomplete: list[str] = []
    error: str | None = None
    try:
        for day, symbol in todo[:max_requests]:
            try:
                items, raw = client.company_news_raw(symbol, day, day)
            except FinnhubError as exc:
                error = f"{symbol} {day.isoformat()}: {exc}"
                break
            status = "empty" if not items else "possibly_incomplete" if len(items) >= CAP_WARNING else "loaded"
            try:
                raw_id = buffer_raw(conn, raw, source=PROVIDER, kind=RAW_KIND, subject=symbol, task_run_id=run.id)
                stored = store_articles(
                    conn,
                    symbol,
                    items,
                    companies=companies,
                    raw_item_id=raw_id,
                    first_seen_at=raw.fetched_at,
                    is_backfill=True,
                    task_run_id=run.id,
                )
                with conn.cursor() as cursor:
                    cursor.execute(
                        """
                        INSERT INTO news_backfill_days (ticker, day, status, items, new_items, fetched_at, task_run_id)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (ticker, day) DO UPDATE SET
                            status = EXCLUDED.status, items = EXCLUDED.items, new_items = EXCLUDED.new_items,
                            fetched_at = EXCLUDED.fetched_at, task_run_id = EXCLUDED.task_run_id
                        """,
                        (symbol, day, status, len(items), stored.new_items, raw.fetched_at, run.id),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            fetched += len(items)
            inserted += stored.new_items
            loaded.append(f"{symbol} {day.isoformat()}")
            if status == "possibly_incomplete":
                incomplete.append(f"{symbol} {day.isoformat()} ({len(items)})")
    finally:
        if finnhub is None:
            client.close()

    meta["loaded"] = len(loaded)
    meta["remaining"] = len(todo) - len(loaded)
    if loaded:
        meta["through"] = loaded[-1]
    if incomplete:
        meta["possibly_incomplete"] = incomplete
    if error is None:
        status = "succeeded"
    else:
        LOGGER.warning("news_backfill_stopped error=%s", error)
        status = "partial" if loaded else "failed"
    return RunResult(
        status=status,
        fetched_count=fetched,
        inserted_count=inserted,
        deduped_count=fetched - inserted,
        error_message=error,
        meta=meta,
    )
