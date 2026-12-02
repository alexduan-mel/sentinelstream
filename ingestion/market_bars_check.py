"""``check_market_bars``: are market-wide bars stored for every trading day? (M5 week 4)

Massive's free plan serves two years of grouped daily bars and drops the oldest day each day
(ADR 0012). ``ingest_market_bars`` loads missing days oldest first, but a day still missing when it
drops out of the plan is lost for good, and the history only grows past two years if every day is
kept. This daily check fails loudly, so the ``task_run_failed`` alarm and the digest's "Other jobs
that failed" line say so while there is still time to load the day:

* **Missing:** a trading day from the first stored day through the latest session Massive has
  published with no row in ``market_bar_days``. Days before the plan's history (``unavailable``)
  and unscheduled closures (``empty``) are rows, so they count as stored.
* **At risk:** a missing day within ``AT_RISK_DAYS`` of dropping out of the plan.
* **Partial:** a ``loaded`` day with fewer than ``PARTIAL_SHARE`` of the median symbol count of the
  ``REFERENCE_DAYS`` loaded days before it (a normal day has about 12,000).

It runs at 08:00 New York time, eight hours after Massive publishes the previous session and long
after ``ingest_market_bars`` (every 10 minutes) has had its chances.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any

from psycopg2.extensions import connection as Connection

from ingestion.market_bars import history_start, trading_days
from ingestion.market_calendar import NEW_YORK, latest_published_session
from orchestration.task_runs import RunResult, TaskRun

TASK_ID = "check_market_bars"
AT_RISK_DAYS = 30
PARTIAL_SHARE = 0.5
REFERENCE_DAYS = 20
LISTED = 10  # days named in the error message


def check_market_bars(run: TaskRun, conn: Connection, *, now: datetime | None = None) -> RunResult:
    now = now or datetime.now(UTC)
    today = now.astimezone(NEW_YORK).date()
    latest = latest_published_session(now)
    with conn.cursor() as cursor:
        cursor.execute("SELECT trading_date, status, symbol_count FROM market_bar_days ORDER BY trading_date")
        days = cursor.fetchall()
    conn.commit()
    if not days:
        return RunResult(
            status="failed", error_message="no market-wide bars are stored yet", meta={"latest": str(latest)}
        )

    first = days[0][0]
    stored = {day for day, _, _ in days}
    missing = [day for day in trading_days(first, latest) if day not in stored]
    drops_out = history_start(today)
    at_risk = [day for day in missing if day < drops_out + timedelta(days=AT_RISK_DAYS)]

    partial: list[str] = []
    counts: list[int] = []
    for day, status, symbols in days:
        if status != "loaded":
            continue
        if len(counts) >= 5 and symbols < PARTIAL_SHARE * median(counts[-REFERENCE_DAYS:]):
            partial.append(f"{day} ({symbols} symbols)")
        counts.append(symbols)

    loaded = [day for day, status, _ in days if status == "loaded"]
    meta: dict[str, Any] = {
        "first": str(first),
        "latest": str(latest),
        "trading_days": len(trading_days(first, latest)),
        "loaded": len(loaded),
        "history_years": round((latest - first).days / 365.25, 2),
        "drops_out_before": str(drops_out),
        "missing": [str(day) for day in missing],
        "at_risk": [str(day) for day in at_risk],
        "partial": partial,
    }
    problems = []
    if missing:
        named = ", ".join(str(day) for day in missing[:LISTED]) + (" …" if len(missing) > LISTED else "")
        problems.append(f"{len(missing)} trading day(s) with no market-wide bars: {named}")
    if at_risk:
        problems.append(
            f"{len(at_risk)} of them drop out of the price plan within {AT_RISK_DAYS} days "
            f"(it keeps days from {drops_out})"
        )
    if partial:
        problems.append(f"{len(partial)} day(s) look partial: " + ", ".join(partial[:LISTED]))
    return RunResult(
        status="failed" if problems else "succeeded",
        fetched_count=len(days),
        error_message="; ".join(problems) or None,
        meta=meta,
    )
