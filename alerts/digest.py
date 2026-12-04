"""``send_daily_digest``: one Slack message a day at 17:30 New York time, sent even when quiet (ADR 0031).

The digest covers every watchlist event first seen since the last digest that was delivered (the
last 24 hours for the first one), by ``events.first_seen_at``, so an event can't fall between two
digests. Backfilled events are never in it. Sections, in order:

1. Important: each high filing, with its Slack status (sent alerts are repeated so the day reads whole).
2. Worth a look, not sent as alerts: each 8-K carrying item 7.01 or 8.01 that isn't high.
3. Other new filings, counted by ticker and form, each form with what it is in plain words.
4. News (ADR 0032): stories judged High, then Medium, then a count of the other stories about each company.
5. Health: the SEC and news polls' runs in the window, how late news reached Finnhub and then Slack,
   and other tasks' failed runs.

``digests`` is the outbox, one row per New York date. The date is that of the latest 17:30 at or
before the run, so "Run now" the next morning retries yesterday's digest rather than sending today's
early. A date already delivered ends the run ``skipped``. A failed send keeps the row ``pending`` with
the error and fails the run, which raises the ``task_run_failed`` alarm; the next delivered digest
starts where the last delivered one ended, so nothing is lost.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from psycopg2.extensions import connection as Connection
from psycopg2.extras import Json

from alerts import slack
from alerts.news_importance import EVENT_LABELS
from alerts.notifier import (
    Digest,
    DigestCount,
    DigestItem,
    DigestNews,
    DigestNewsCount,
    DigestNewsDelay,
    DigestPolls,
    Notifier,
    NotifierConfigError,
    NotifierError,
)
from filings.edgar import sec_index_url
from filings.form_8k import item_title
from ingestion.events import NEWS_SOURCE, SEC_SOURCE
from ingestion.market_calendar import NEW_YORK
from orchestration.task_runs import RunResult, TaskRun

LOGGER = logging.getLogger(__name__)

TASK_ID = "send_daily_digest"
SEND_AT = time(17, 30)
LATE_AFTER = timedelta(minutes=30)
FIRST_WINDOW = timedelta(hours=24)
POLL_TASK = "ingest_sec_filings"
NEWS_POLL_TASK = "ingest_news"
POLL_EVERY = timedelta(minutes=5)
WORTH_A_LOOK = frozenset({"7.01", "8.01"})
FORMS_8K = frozenset({"8-K", "8-K/A"})


def digest_date_for(now: datetime) -> date:
    """The New York date of the latest 17:30 at or before ``now``."""
    local = now.astimezone(NEW_YORK)
    return local.date() if local.time() >= SEND_AT else local.date() - timedelta(days=1)


def scheduled_at(day: date) -> datetime:
    return datetime.combine(day, SEND_AT, NEW_YORK).astimezone(UTC)


def _window_start(conn: Connection, now: datetime) -> datetime:
    with conn.cursor() as cursor:
        cursor.execute("SELECT max(window_end) FROM digests WHERE status = 'delivered'")
        last = cursor.fetchone()[0]
    if last is None or last >= now:
        return now - FIRST_WINDOW
    return last


def _items(conn: Connection, start: datetime, end: datetime) -> list[tuple[Any, ...]]:
    """One row per filing with a news event first seen in the window."""
    with conn.cursor() as cursor:
        cursor.execute(
            """
            WITH new AS (
                SELECT e.payload_ref AS accession_no, array_agg(DISTINCT e.ticker ORDER BY e.ticker) AS tickers
                FROM events e
                WHERE e.source = %(source)s AND NOT e.is_backfill
                  AND e.first_seen_at >= %(start)s AND e.first_seen_at < %(end)s
                GROUP BY e.payload_ref
            )
            SELECT f.accession_no, new.tickers, f.form_type, f.items, f.accepted_at, f.cik,
                   high.reasons, d.status, d.delivered_at, COALESCE(d.skip_reason, d.last_error)
            FROM new
            JOIN filings f ON f.accession_no = new.accession_no
            CROSS JOIN LATERAL (
                -- The rule's reasons for the companies it is high (and news) for.
                SELECT array_agg(DISTINCT l.materiality_reason) FILTER (
                           WHERE l.materiality = 'high' AND NOT l.is_backfill) AS reasons
                FROM filing_issuers l
                WHERE l.accession_no = f.accession_no
            ) high
            LEFT JOIN alert_deliveries d ON d.accession_no = f.accession_no AND d.channel = 'slack'
            ORDER BY f.accepted_at, f.accession_no
            """,
            {"source": SEC_SOURCE, "start": start, "end": end},
        )
        return cursor.fetchall()


def _news(conn: Connection, start: datetime, end: datetime) -> list[tuple[Any, ...]]:
    """One row per news story with a live event first seen in the window, with its most important
    score and its Slack delivery (ADR 0032). Backfilled news is never here."""
    with conn.cursor() as cursor:
        cursor.execute(
            """
            WITH new AS (
                SELECT e.payload_ref::bigint AS story_id, array_agg(DISTINCT e.ticker ORDER BY e.ticker) AS tickers,
                       max(e.link_confidence) AS best_link
                FROM events e
                WHERE e.source = %(source)s AND NOT e.is_backfill
                  AND e.first_seen_at >= %(start)s AND e.first_seen_at < %(end)s
                GROUP BY e.payload_ref
            )
            SELECT s.id, new.tickers, new.best_link, first_item.headline, first_item.url, s.first_published_at,
                   score.importance, score.event_type, d.status, d.delivered_at, COALESCE(d.skip_reason, d.last_error)
            FROM new
            JOIN news_stories s ON s.id = new.story_id
            CROSS JOIN LATERAL (
                SELECT headline, url FROM news_items WHERE story_id = s.id ORDER BY published_at, id LIMIT 1
            ) first_item
            LEFT JOIN LATERAL (
                SELECT importance, event_type FROM news_current_scores WHERE story_id = s.id
                ORDER BY CASE importance WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, scored_at DESC
                LIMIT 1
            ) score ON TRUE
            LEFT JOIN news_deliveries d ON d.story_id = s.id AND d.channel = 'slack'
            ORDER BY s.first_published_at, s.id
            """,
            {"source": NEWS_SOURCE, "start": start, "end": end},
        )
        return cursor.fetchall()


def _news_delay(conn: Connection, start: datetime, end: datetime) -> DigestNewsDelay:
    """Finnhub's delay and ours, as medians in minutes over the window (see ``DigestNewsDelay``)."""
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT count(*),
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM first_seen_at - published_at)) / 60
            FROM news_items
            WHERE NOT is_backfill AND time_precision <> 'date'
              AND first_seen_at >= %(start)s AND first_seen_at < %(end)s
            """,
            {"start": start, "end": end},
        )
        articles, finnhub = cursor.fetchone()
        cursor.execute(
            """
            SELECT count(*),
                   percentile_cont(0.5) WITHIN GROUP (
                       ORDER BY extract(epoch FROM d.delivered_at - s.first_seen_at)
                   ) / 60
            FROM news_deliveries d JOIN news_stories s ON s.id = d.story_id
            WHERE d.status = 'delivered' AND d.delivered_at >= %(start)s AND d.delivered_at < %(end)s
            """,
            {"start": start, "end": end},
        )
        sent, ours = cursor.fetchone()
    return DigestNewsDelay(
        finnhub_articles=articles,
        finnhub_median_minutes=None if finnhub is None else max(float(finnhub), 0.0),
        alerts_sent=sent,
        our_median_minutes=None if ours is None else max(float(ours), 0.0),
    )


def _polls(conn: Connection, start: datetime, end: datetime, task: str = POLL_TASK) -> DigestPolls:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT status, count(*), max(completed_at) FILTER (WHERE status = 'succeeded')
            FROM task_runs
            WHERE task_id = %s AND created_at >= %s AND created_at < %s AND status NOT IN ('pending', 'running')
            GROUP BY status
            """,
            (task, start, end),
        )
        by_status = {status: (count, last) for status, count, last in cursor.fetchall()}
        cursor.execute(
            """
            SELECT task_id, count(*) FROM task_runs
            WHERE status = 'failed' AND task_id NOT IN (%s, %s, %s) AND created_at >= %s AND created_at < %s
            GROUP BY task_id
            """,
            (POLL_TASK, NEWS_POLL_TASK, TASK_ID, start, end),
        )
        failed_tasks = dict(cursor.fetchall())
    succeeded, last = by_status.pop("succeeded", (0, None))
    return DigestPolls(
        runs=succeeded + sum(count for count, _ in by_status.values()),
        succeeded=succeeded,
        expected=int((end - start) / POLL_EVERY),
        last_succeeded_at=last,
        other_statuses={status: count for status, (count, _) in by_status.items()},
        failed_tasks=failed_tasks,
    )


def build_digest(conn: Connection, day: date, start: datetime, end: datetime) -> Digest:
    high: list[DigestItem] = []
    worth: list[DigestItem] = []
    counts: dict[tuple[str, str], int] = {}
    for accession, tickers, form_type, items, accepted_at, cik, reasons, status, delivered_at, detail in _items(
        conn, start, end
    ):
        url = sec_index_url(cik, accession)
        if reasons:
            high.append(
                DigestItem(
                    accession,
                    tuple(tickers),
                    form_type,
                    tuple(sorted(reasons)),
                    accepted_at,
                    url,
                    delivery=status,
                    delivered_at=delivered_at,
                    delivery_detail=detail,
                )
            )
        elif form_type in FORMS_8K and WORTH_A_LOOK & set(items):
            titled = tuple(f"Item {number} {item_title(number) or ''}".strip() for number in items)
            worth.append(DigestItem(accession, tuple(tickers), form_type, titled, accepted_at, url))
        else:
            for ticker in tickers:
                counts[(ticker, form_type)] = counts.get((ticker, form_type), 0) + 1
    news_high: list[DigestNews] = []
    news_worth: list[DigestNews] = []
    news_counts: dict[str, int] = {}
    for (
        story_id,
        tickers,
        best_link,
        headline,
        url,
        published_at,
        importance,
        event_type,
        status,
        delivered_at,
        detail,
    ) in _news(conn, start, end):
        event = EVENT_LABELS.get(event_type, event_type) if event_type else ""
        if importance == "high":
            news_high.append(
                DigestNews(
                    story_id,
                    tuple(tickers),
                    headline,
                    url,
                    event,
                    published_at,
                    delivery=status,
                    delivered_at=delivered_at,
                    delivery_detail=detail,
                )
            )
        elif importance == "medium":
            news_worth.append(DigestNews(story_id, tuple(tickers), headline, url, event, published_at))
        elif best_link >= 1:
            # Counted only when it is about a company: stories that just mention one are noise here.
            for ticker in tickers:
                news_counts[ticker] = news_counts.get(ticker, 0) + 1
    return Digest(
        digest_date=day,
        window_start=start,
        window_end=end,
        late=end > scheduled_at(day) + LATE_AFTER,
        high=tuple(high),
        worth_a_look=tuple(worth),
        counts=tuple(
            DigestCount(ticker, form, n)
            for (ticker, form), n in sorted(counts.items(), key=lambda kv: (kv[0][0], -kv[1], kv[0][1]))
        ),
        polls=_polls(conn, start, end),
        news_high=tuple(news_high),
        news_worth=tuple(news_worth),
        news_counts=tuple(
            DigestNewsCount(t, n) for t, n in sorted(news_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ),
        news_polls=_polls(conn, start, end, NEWS_POLL_TASK),
        news_delay=_news_delay(conn, start, end),
    )


def _record(digest: Digest) -> dict[str, Any]:
    """What is stored with the digest: the text sent and what went into it."""
    return {
        "text": slack.format_digest(digest),
        "high": [item.accession_no for item in digest.high],
        "worth_a_look": [item.accession_no for item in digest.worth_a_look],
        "counts": [[c.ticker, c.form_type, c.count] for c in digest.counts],
        "news_high": [item.story_id for item in digest.news_high],
        "news_worth": [item.story_id for item in digest.news_worth],
        "news_counts": [[c.ticker, c.count] for c in digest.news_counts],
        "news_delay": None if digest.news_delay is None else asdict(digest.news_delay),
        "polls": {"runs": digest.polls.runs, "succeeded": digest.polls.succeeded, "expected": digest.polls.expected},
    }


def send_daily_digest(
    run: TaskRun, conn: Connection, *, notifier: Notifier | None = None, now: datetime | None = None
) -> RunResult:
    now = now or datetime.now(UTC)
    day = digest_date_for(now)
    with conn.cursor() as cursor:
        cursor.execute("SELECT status FROM digests WHERE digest_date = %s", (day,))
        existing = cursor.fetchone()
    if existing is not None and existing[0] == "delivered":
        conn.commit()
        return RunResult(status="skipped", meta={"digest_date": day.isoformat(), "message": "already_delivered"})

    start = _window_start(conn, now)
    digest = build_digest(conn, day, start, now)
    record = _record(digest)
    with conn.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO digests (digest_date, window_start, window_end, status, message, task_run_id)
            VALUES (%s, %s, %s, 'pending', %s, %s)
            ON CONFLICT (digest_date) DO UPDATE
            SET window_start = EXCLUDED.window_start, window_end = EXCLUDED.window_end, message = EXCLUDED.message,
                task_run_id = EXCLUDED.task_run_id, updated_at = NOW()
            """,
            (day, start, now, Json(record), run.id),
        )
    conn.commit()

    meta: dict[str, Any] = {
        "digest_date": day.isoformat(),
        "window_start": start.isoformat(),
        "window_end": now.isoformat(),
        "high": len(digest.high),
        "worth_a_look": len(digest.worth_a_look),
        "counted": sum(c.count for c in digest.counts),
        "news_high": len(digest.news_high),
        "news_worth": len(digest.news_worth),
        "news_counted": sum(c.count for c in digest.news_counts),
        "late": digest.late,
    }
    error: str | None = None
    try:
        channel = notifier or slack.SlackNotifier.from_env()
        try:
            channel.send_digest(digest)
        finally:
            if notifier is None:
                channel.close()
    except (NotifierConfigError, NotifierError) as exc:
        error = str(exc)
    with conn.cursor() as cursor:
        if error is None:
            cursor.execute(
                """
                UPDATE digests SET status = 'delivered', delivered_at = NOW(), attempts = attempts + 1,
                                   last_error = NULL, updated_at = NOW()
                WHERE digest_date = %s
                """,
                (day,),
            )
        else:
            cursor.execute(
                "UPDATE digests SET attempts = attempts + 1, last_error = %s, updated_at = NOW() "
                "WHERE digest_date = %s",
                (error, day),
            )
    conn.commit()
    if error is not None:
        LOGGER.warning("digest_send_failed digest_date=%s error=%s", day, error)
        return RunResult(status="failed", error_message=f"digest for {day} not sent: {error}", meta=meta)
    LOGGER.info("digest_sent digest_date=%s high=%d", day, len(digest.high))
    return RunResult(status="succeeded", inserted_count=1, meta=meta)
