"""Important news to Slack, at most once per story, behind the owner's switch (ADR 0032, step 3a)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from psycopg2.extras import Json

from alerts.news_push import DAILY_CAP, deliver_news
from alerts.notifier import NewsAlert, NotifierConfigError, NotifierError
from alerts.slack import format_news
from tests.test_news import _rows

NOW = datetime(2026, 12, 2, 15, 0, tzinfo=UTC)  # 10:00 in New York


def _story(conn, headline: str, *, minutes_ago: int = 10, ticker: str = "NBIS", importance: str = "high") -> int:
    """A live story about ``ticker``, judged by Claude."""
    published = NOW - timedelta(minutes=minutes_ago)
    with conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO news_stories (simhash, headline, first_published_at, first_seen_at, known_at, is_backfill) "
            "VALUES (0, %s, %s, %s, %s, false) RETURNING id",
            (headline, published, published + timedelta(minutes=3), published),
        )
        story_id = cursor.fetchone()[0]
        cursor.execute(
            "INSERT INTO news_items (provider, provider_id, story_id, requested_symbols, headline, summary, outlet, "
            "url, published_at, time_precision, first_seen_at, known_at, simhash, is_backfill) "
            "VALUES ('finnhub', %s, %s, ARRAY[%s], %s, 'summary', 'Yahoo', 'https://finnhub.io/n', %s, 'second', "
            "%s, %s, 0, false)",
            (str(story_id), story_id, ticker, headline, published, published + timedelta(minutes=3), published),
        )
        cursor.execute(
            "INSERT INTO news_scores (story_id, ticker, scorer, version, about_company, event_type, importance, "
            "reason, evidence, claude_called) VALUES (%s, %s, 'claude', 1, true, 'debt_or_share_offering', %s, "
            "'Nebius proposed a convertible notes offering.', %s, true)",
            (story_id, ticker, importance, headline.split()[0]),
        )
    conn.commit()
    return story_id


def _switch(conn, enabled: bool) -> None:
    with conn.cursor() as cursor:
        cursor.execute("UPDATE app_settings SET value = %s WHERE key = 'news_alerts'", (Json({"enabled": enabled}),))
    conn.commit()


def _deliveries(conn) -> list[tuple]:
    return _rows(
        conn,
        "SELECT s.headline, d.status, d.skip_reason FROM news_deliveries d JOIN news_stories s ON s.id = d.story_id "
        "ORDER BY s.first_published_at",
    )


def _deliver(conn, notifier, now=NOW):
    return deliver_news(conn, channel="slack", make_notifier=lambda: notifier, run_id=None, now=now)


def test_a_high_story_is_sent_once(connect_app_db, notifier) -> None:
    conn = connect_app_db()
    _story(conn, "Nebius announces $4.5 billion convertible notes offering")
    _story(conn, "Nebius shares slip", importance="medium")

    stats = _deliver(conn, notifier)
    again = _deliver(conn, notifier)

    assert (stats.queued, stats.delivered, again.queued) == (1, 1, 0)
    [news] = notifier.news
    assert isinstance(news, NewsAlert)
    assert (news.ticker, news.event, news.judged_by) == ("NBIS", "Debt or share offering", "Claude Haiku")
    assert _deliveries(conn) == [("Nebius announces $4.5 billion convertible notes offering", "delivered", None)]


def test_the_message_says_it_is_news_and_why(notifier) -> None:
    published = datetime(2026, 12, 1, 12, 1, tzinfo=UTC)
    text = format_news(
        NewsAlert(
            story_id=1,
            ticker="AMZN",
            headline="Amazon.com, Inc. Announces Proposed Offering of $13 Billion <Notes>",
            url="https://finnhub.io/api/news?id=7",
            outlets=("Benzinga", "Yahoo"),
            published_at=published,
            first_seen_at=published + timedelta(minutes=4),
            event="Debt or share offering",
            reason="Amazon proposed a $13 billion convertible notes offering.",
            evidence="Proposed Offering of $13 Billion",
            judged_by="Claude Haiku",
        )
    )
    assert text.splitlines() == [
        "*News · AMZN* · <https://finnhub.io/api/news?id=7|Amazon.com, Inc. Announces Proposed Offering of $13 "
        "Billion &lt;Notes&gt;>",
        "Debt or share offering: Amazon proposed a $13 billion convertible notes offering.",
        "_“Proposed Offering of $13 Billion” · judged by Claude Haiku_",
        "Published 07:01 ET · seen 07:05 ET · Benzinga + Yahoo",
        "_News alerts can be switched off in the app: Alerts › News._",
    ]


def test_switched_off_news_is_skipped_and_never_sent_later(connect_app_db, notifier) -> None:
    conn = connect_app_db()
    _switch(conn, False)
    _story(conn, "Nebius announces $4.5 billion convertible notes offering", minutes_ago=20)

    off = _deliver(conn, notifier)
    _switch(conn, True)
    _story(conn, "Nebius appoints a new CFO", minutes_ago=5)
    on = _deliver(conn, notifier)

    assert off.skip_reasons == {"switch_off": 1} and notifier.news[0].headline == "Nebius appoints a new CFO"
    assert on.delivered == 1 and len(notifier.news) == 1
    assert [row[1:] for row in _deliveries(conn)] == [("skipped", "news alerts were off"), ("delivered", None)]


def test_turning_it_off_stops_the_next_message(connect_app_db, notifier) -> None:
    conn = connect_app_db()
    _story(conn, "Nebius announces $4.5 billion convertible notes offering", minutes_ago=20)
    _story(conn, "Nebius appoints a new CFO", minutes_ago=5)
    first_send = notifier.send_news

    def send_then_switch_off(news):
        first_send(news)
        _switch(connect_app_db(), False)

    notifier.send_news = send_then_switch_off
    stats = _deliver(conn, notifier)

    assert stats.delivered == 1 and len(notifier.news) == 1
    assert [row[1:] for row in _deliveries(conn)] == [("delivered", None), ("skipped", "news alerts were off")]


def test_at_most_three_a_company_each_new_york_day(connect_app_db, notifier) -> None:
    conn = connect_app_db()
    for n in range(DAILY_CAP + 1):
        _story(conn, f"Nebius story {n} offering", minutes_ago=50 - n)
    _story(conn, "Amazon offering", minutes_ago=1, ticker="AMZN")

    stats = _deliver(conn, notifier)

    assert stats.delivered == DAILY_CAP + 1  # three for NBIS, one for AMZN
    assert stats.skip_reasons == {"daily_cap": 1}
    assert _deliveries(conn)[DAILY_CAP][1:] == ("skipped", "NBIS already had 3 news alerts that day")


def test_old_news_is_not_pushed(connect_app_db, notifier) -> None:
    conn = connect_app_db()
    _story(conn, "Nebius announces $4.5 billion convertible notes offering", minutes_ago=7 * 60)

    stats = _deliver(conn, notifier)

    assert stats.skip_reasons == {"too_old": 1} and notifier.news == []


def test_a_failed_send_stays_pending_and_is_retried(connect_app_db, notifier) -> None:
    conn = connect_app_db()
    _story(conn, "Nebius announces $4.5 billion convertible notes offering")
    notifier.fail_with = NotifierError("Slack answered HTTP 500")

    failed = _deliver(conn, notifier)
    assert failed.errors and _deliveries(conn)[0][1] == "pending"

    notifier.fail_with = None
    retried = _deliver(conn, notifier)
    assert retried.delivered == 1 and _deliveries(conn)[0][1] == "delivered"


def test_no_webhook_keeps_it_waiting(connect_app_db) -> None:
    conn = connect_app_db()
    _story(conn, "Nebius announces $4.5 billion convertible notes offering")

    def no_webhook():
        raise NotifierConfigError("SLACK_WEBHOOK_URL is not set")

    stats = deliver_news(conn, channel="slack", make_notifier=no_webhook, now=NOW)
    assert stats.errors == ["1 news alert(s) waiting: SLACK_WEBHOOK_URL is not set"]
    assert _deliveries(conn)[0][1] == "pending"


# --- the switch in the app -------------------------------------------------------------------------


def test_the_switch_needs_a_session(api_client) -> None:
    assert api_client.get("/api/settings/news-alerts").status_code == 401
    assert api_client.put("/api/settings/news-alerts", json={"enabled": False}).status_code == 401


def test_the_switch_starts_on_and_records_who_turned_it_off(signed_in_client, connect_app_db) -> None:
    assert signed_in_client.get("/api/settings/news-alerts").json()["enabled"] is True

    off = signed_in_client.put("/api/settings/news-alerts", json={"enabled": False}).json()

    assert off["enabled"] is False and off["updated_by"] == "admin" and off["updated_at"]
    assert _rows(connect_app_db(), "SELECT value FROM app_settings WHERE key = 'news_alerts'") == [
        ({"enabled": False},)
    ]
    assert signed_in_client.put("/api/settings/news-alerts", json={"enabled": "maybe"}).status_code == 422
