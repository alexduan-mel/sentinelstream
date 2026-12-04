"""Push news judged important to Slack, at most once per story, behind an off switch (ADR 0032, step 3a).

Runs at the end of ``ingest_news``, after scoring, so a story can reach Slack in the poll that found
it. Like ``alerts.deliver`` for filings:

1. **Queue.** Every live story whose current score (its newest) is ``high`` for a company it is
   about, and no ``news_deliveries`` row for the channel yet, gets one: ``pending``, or ``skipped``
   with the reason when the switch is off, when keyword rules judged it rather than Claude, when
   Claude called it a follow-up of important news already seen, when it was published more than
   ``MAX_AGE`` before it was judged (old news, say after an outage), or when the company already has
   ``DAILY_CAP`` news alerts queued or sent that New York day. Skipped stays skipped: turning the
   switch back on sends no backlog.
2. **Expire** pending rows published more than ``MAX_AGE`` ago.
3. **Send** what is pending, oldest first. The switch is read again just before each send, so turning
   it off stops the next message. The notifier is made only when something is pending; the first
   failure stops sending, and the rest stay pending for the next poll.

The switch is ``app_settings['news_alerts'].enabled``; filing alerts never read it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg2.extensions import connection as Connection

from alerts.news_importance import EVENT_LABELS
from alerts.notifier import NewsAlert, Notifier, NotifierConfigError, NotifierError
from ingestion.market_calendar import NEW_YORK

LOGGER = logging.getLogger(__name__)

SETTING = "news_alerts"
DAILY_CAP = 3
MAX_AGE_HOURS = 6
MAX_AGE = timedelta(hours=MAX_AGE_HOURS)


def news_alerts_enabled(conn: Connection) -> bool:
    """The switch; on unless the owner turned it off."""
    with conn.cursor() as cursor:
        cursor.execute("SELECT value->>'enabled' FROM app_settings WHERE key = %s", (SETTING,))
        row = cursor.fetchone()
    conn.commit()
    return row is None or row[0] != "false"


@dataclass
class NewsDeliveryStats:
    queued: int = 0
    skipped: int = 0
    delivered: int = 0
    pending: int = 0
    skip_reasons: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def as_meta(self) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "queued": self.queued,
            "skipped": self.skipped,
            "delivered": self.delivered,
            "pending": self.pending,
        }
        if self.skip_reasons:
            meta["skip_reasons"] = self.skip_reasons
        return meta


def _ny_midnight(now: datetime) -> datetime:
    return now.astimezone(NEW_YORK).replace(hour=0, minute=0, second=0, microsecond=0)


def _queue(conn: Connection, channel: str, now: datetime, run_id: int | None, stats: NewsDeliveryStats) -> None:
    enabled = news_alerts_enabled(conn)
    with conn.cursor() as cursor:
        # One candidate per story: its current high score for a company it is about (the earliest, if two).
        cursor.execute(
            """
            SELECT DISTINCT ON (s.id) s.id, sc.ticker, s.first_published_at, sc.scorer, sc.follow_up
            FROM news_current_scores sc
            JOIN news_stories s ON s.id = sc.story_id
            WHERE sc.importance = 'high' AND sc.about_company AND NOT s.is_backfill
              AND NOT EXISTS (SELECT 1 FROM news_deliveries d WHERE d.story_id = s.id AND d.channel = %s)
            ORDER BY s.id, sc.scored_at
            """,
            (channel,),
        )
        candidates = sorted(cursor.fetchall(), key=lambda row: (row[2], row[0]))
        cursor.execute(
            """
            SELECT ticker, count(*) FROM news_deliveries
            WHERE channel = %s AND status IN ('pending', 'delivered') AND created_at >= %s
            GROUP BY ticker
            """,
            (channel, _ny_midnight(now)),
        )
        used = dict(cursor.fetchall())
        for story_id, ticker, published_at, scorer, follow_up in candidates:
            # (what the run's meta counts, what the row says)
            skip: tuple[str, str] | None = None
            if not enabled:
                skip = ("switch_off", "news alerts were off")
            elif scorer != "claude":
                skip = ("rules", "judged by keyword rules, which never send alerts")
            elif follow_up:
                skip = ("follow_up", "more on news already seen in the last 3 days")
            elif published_at < now - MAX_AGE:
                skip = ("too_old", f"published more than {MAX_AGE_HOURS} hours before it was judged")
            elif used.get(ticker, 0) >= DAILY_CAP:
                skip = ("daily_cap", f"{ticker} already had {DAILY_CAP} news alerts that day")
            else:
                used[ticker] = used.get(ticker, 0) + 1
            reason = skip[1] if skip else None
            cursor.execute(
                """
                INSERT INTO news_deliveries (story_id, channel, ticker, status, skip_reason, task_run_id)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (story_id, channel) DO NOTHING
                """,
                (story_id, channel, ticker, "skipped" if reason else "pending", reason, run_id),
            )
            if skip:
                stats.skipped += 1
                stats.skip_reasons[skip[0]] = stats.skip_reasons.get(skip[0], 0) + 1
            else:
                stats.queued += 1
    conn.commit()


def _skip_pending(conn: Connection, channel: str, *, reason: str, published_before: datetime | None = None) -> int:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            UPDATE news_deliveries d
            SET status = 'skipped', skip_reason = %(reason)s || COALESCE(': ' || d.last_error, '')
            FROM news_stories s
            WHERE s.id = d.story_id AND d.channel = %(channel)s AND d.status = 'pending'
              AND (%(before)s::timestamptz IS NULL OR s.first_published_at < %(before)s)
            """,
            {"channel": channel, "reason": reason, "before": published_before},
        )
        count = cursor.rowcount
    conn.commit()
    return count


def _pending(conn: Connection, channel: str) -> list[NewsAlert]:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT s.id, d.ticker, first_item.headline, first_item.url, outlets.names, s.first_published_at,
                   s.first_seen_at, sc.event_type, sc.reason, sc.evidence, sc.scorer
            FROM news_deliveries d
            JOIN news_stories s ON s.id = d.story_id
            CROSS JOIN LATERAL (
                SELECT headline, url FROM news_items WHERE story_id = s.id ORDER BY published_at, id LIMIT 1
            ) first_item
            CROSS JOIN LATERAL (
                SELECT COALESCE(array_agg(DISTINCT outlet ORDER BY outlet) FILTER (WHERE outlet IS NOT NULL),
                                ARRAY[]::text[]) AS names
                FROM news_items WHERE story_id = s.id
            ) outlets
            CROSS JOIN LATERAL (
                SELECT event_type, reason, evidence, scorer FROM news_current_scores
                WHERE story_id = s.id AND ticker = d.ticker
            ) sc
            WHERE d.channel = %s AND d.status = 'pending'
            ORDER BY s.first_published_at, s.id
            """,
            (channel,),
        )
        rows = cursor.fetchall()
    conn.commit()
    return [
        NewsAlert(
            story_id=row[0],
            ticker=row[1],
            headline=row[2],
            url=row[3],
            outlets=tuple(row[4]),
            published_at=row[5],
            first_seen_at=row[6],
            event=EVENT_LABELS.get(row[7], row[7]),
            reason=row[8],
            evidence=row[9],
            judged_by="Claude Haiku" if row[10] == "claude" else "keyword rules",
        )
        for row in rows
    ]


def _record(conn: Connection, channel: str, story_id: int, run_id: int | None, error: str | None) -> None:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            UPDATE news_deliveries
            SET attempts = attempts + 1, last_attempt_at = NOW(), task_run_id = %(run_id)s, last_error = %(error)s,
                status = CASE WHEN %(error)s::text IS NULL THEN 'delivered' ELSE status END,
                delivered_at = CASE WHEN %(error)s::text IS NULL THEN NOW() END
            WHERE story_id = %(story)s AND channel = %(channel)s AND status = 'pending'
            """,
            {"run_id": run_id, "error": error, "story": story_id, "channel": channel},
        )
    conn.commit()


def deliver_news(
    conn: Connection,
    *,
    channel: str,
    make_notifier: Callable[[], Notifier],
    run_id: int | None = None,
    now: datetime | None = None,
) -> NewsDeliveryStats:
    stats = NewsDeliveryStats()
    now = now or datetime.now(UTC)
    _queue(conn, channel, now, run_id, stats)
    stats.skipped += _skip_pending(
        conn,
        channel,
        reason=f"not sent within {MAX_AGE_HOURS} hours of publication",
        published_before=now - MAX_AGE,
    )
    alerts = _pending(conn, channel)
    stats.pending = len(alerts)
    if not alerts:
        return stats
    try:
        notifier = make_notifier()
    except NotifierConfigError as exc:
        stats.errors.append(f"{len(alerts)} news alert(s) waiting: {exc}")
        return stats
    try:
        for news in alerts:
            if not news_alerts_enabled(conn):
                stats.skipped += _skip_pending(conn, channel, reason="news alerts were off")
                stats.pending = 0
                break
            try:
                notifier.send_news(news)
            except NotifierError as exc:
                _record(conn, channel, news.story_id, run_id, str(exc))
                stats.errors.append(f"news story {news.story_id}: {exc}")
                LOGGER.warning("news_delivery_failed channel=%s story=%d error=%s", channel, news.story_id, exc)
                break
            _record(conn, channel, news.story_id, run_id, None)
            stats.delivered += 1
            stats.pending -= 1
            LOGGER.info(
                "news_delivered channel=%s story=%d ticker=%s latency_seconds=%.0f",
                channel,
                news.story_id,
                news.ticker,
                (datetime.now(UTC) - news.published_at).total_seconds(),
            )
    finally:
        notifier.close()
    return stats
