"""The daily digest (ADR 0031): what goes in it, once per New York date, and how a failed send is retried."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import httpx

from alerts.digest import digest_date_for, send_daily_digest
from alerts.notifier import Digest, DigestItem, DigestNewsDelay, DigestPolls, NotifierError
from alerts.slack import DIGEST_LINES, SlackNotifier, form_label, form_with_meaning, format_digest
from ingestion.events import record_sec_events
from ingestion.http import Pacer
from orchestration.task_runs import TaskRun, enqueue_run

NVDA_CIK = "0001045810"
AMZN_CIK = "0001018724"
# Tuesday 8 Dec 2026, 17:30:30 ET (EST is UTC-5).
NOW = datetime(2026, 12, 8, 22, 30, 30, tzinfo=UTC)
DAY = date(2026, 12, 8)
EARNINGS = "0001045810-26-000201"
PRESS = "0001018724-26-000202"
SWITCH = "\n_News alerts can be switched off in the app: Events › News._"


class RecordingNotifier:
    channel = "slack"

    def __init__(self) -> None:
        self.digests: list[Digest] = []
        self.failure: str | None = None

    def send(self, alert) -> None:  # alerts are not this test's subject
        raise AssertionError("the digest never sends alerts")

    def send_digest(self, digest: Digest) -> None:
        if self.failure:
            raise NotifierError(self.failure)
        self.digests.append(digest)

    def close(self) -> None:
        pass


def _run(conn) -> TaskRun:
    run_id = enqueue_run(conn, "send_daily_digest", trigger_source="test", run_mode="manual", requested_by="pytest")
    conn.commit()
    return TaskRun(run_id, "send_daily_digest", "t", "test", "manual", "pytest", [], None, False, {})


def _filing(
    cursor,
    accession: str,
    cik: str,
    form: str,
    items: list[str],
    *,
    seen: datetime,
    materiality: str = "low",
    reason: str = "not pushed in v0",
    backfill: bool = False,
) -> None:
    accepted = seen - timedelta(minutes=2)
    cursor.execute(
        "INSERT INTO filings (accession_no, cik, form_type, items, filed_date, accepted_at, known_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (accession, cik, form, items, accepted.date(), accepted, accepted),
    )
    cursor.execute(
        "INSERT INTO filing_issuers (accession_no, cik, is_backfill, first_seen_at, materiality, materiality_reason, "
        "classified_at) VALUES (%s, %s, %s, %s, %s, %s, NOW())",
        (accession, cik, backfill, seen, materiality, reason),
    )
    record_sec_events(cursor, [(accession, cik)])


def _poll_run(cursor, status: str, at: datetime, task_id: str = "ingest_sec_filings") -> None:
    cursor.execute(
        "INSERT INTO task_runs (task_id, trace_id, status, created_at, started_at, completed_at) "
        "VALUES (%s, gen_random_uuid(), %s, %s, %s, %s)",
        (task_id, status, at, at, at + timedelta(seconds=20)),
    )


def _seed(conn) -> None:
    with conn.cursor() as cursor:
        cursor.execute("UPDATE instruments SET cik = %s WHERE symbol = 'NVDA'", (NVDA_CIK,))
        cursor.execute("UPDATE instruments SET cik = %s WHERE symbol = 'AMZN'", (AMZN_CIK,))
        hour = NOW - timedelta(hours=1)
        _filing(
            cursor,
            EARNINGS,
            NVDA_CIK,
            "8-K",
            ["2.02", "9.01"],
            seen=hour,
            materiality="high",
            reason="Item 2.02 Results of Operations and Financial Condition",
        )
        cursor.execute(
            "INSERT INTO alert_deliveries (accession_no, channel, status, attempts, delivered_at) "
            "VALUES (%s, 'slack', 'delivered', 1, %s)",
            (EARNINGS, hour + timedelta(minutes=1)),
        )
        _filing(cursor, PRESS, AMZN_CIK, "8-K", ["8.01", "9.01"], seen=hour)
        _filing(cursor, "0001018724-26-000203", AMZN_CIK, "4", [], seen=hour)
        _filing(cursor, "0001018724-26-000204", AMZN_CIK, "4", [], seen=hour)
        _filing(cursor, "0001045810-26-000205", NVDA_CIK, "144", [], seen=hour)
        # Out: history, and a filing first seen before the window.
        _filing(cursor, "0001045810-26-000206", NVDA_CIK, "8-K", ["8.01"], seen=hour, backfill=True)
        _filing(cursor, "0001045810-26-000207", NVDA_CIK, "8-K", ["7.01"], seen=NOW - timedelta(days=2))
        for minutes in (5, 10, 15):
            _poll_run(cursor, "succeeded", NOW - timedelta(minutes=minutes))
        _poll_run(cursor, "failed", NOW - timedelta(minutes=20))
        _poll_run(cursor, "failed", NOW - timedelta(hours=2), task_id="ingest_prices")
    conn.commit()


def _digests(conn) -> list[tuple]:
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT digest_date, window_start, window_end, status, attempts, last_error, message "
            "FROM digests ORDER BY digest_date"
        )
        rows = cursor.fetchall()
    conn.rollback()
    return rows


def test_the_digest_date_is_that_of_the_latest_1730_in_new_york() -> None:
    assert digest_date_for(datetime(2026, 12, 8, 22, 30, tzinfo=UTC)) == date(2026, 12, 8)  # 17:30 ET
    assert digest_date_for(datetime(2026, 12, 8, 22, 29, tzinfo=UTC)) == date(2026, 12, 7)  # 17:29 ET
    # "Run now" the next morning retries yesterday's digest instead of sending today's early.
    assert digest_date_for(datetime(2026, 12, 9, 14, 0, tzinfo=UTC)) == date(2026, 12, 8)
    # In summer New York is UTC-4.
    assert digest_date_for(datetime(2026, 7, 1, 21, 30, tzinfo=UTC)) == date(2026, 7, 1)


def test_the_digest_lists_high_then_worth_a_look_then_counts_then_polls(connect_app_db) -> None:
    conn = connect_app_db()
    _seed(conn)
    notifier = RecordingNotifier()

    result = send_daily_digest(_run(conn), conn, notifier=notifier, now=NOW)

    assert result.status == "succeeded"
    [digest] = notifier.digests
    assert [(i.accession_no, i.tickers, i.lines, i.delivery) for i in digest.high] == [
        (EARNINGS, ("NVDA",), ("Item 2.02 Results of Operations and Financial Condition",), "delivered")
    ]
    assert [(i.accession_no, i.lines) for i in digest.worth_a_look] == [
        (PRESS, ("Item 8.01 Other Events", "Item 9.01 Financial Statements and Exhibits"))
    ]
    assert [(c.ticker, c.form_type, c.count) for c in digest.counts] == [("AMZN", "4", 2), ("NVDA", "144", 1)]
    polls = digest.polls
    assert (polls.runs, polls.succeeded, polls.other_statuses, polls.failed_tasks) == (
        4,
        3,
        {"failed": 1},
        {"ingest_prices": 1},
    )
    assert polls.expected == 288 and polls.looks_stopped  # the first window is 24 hours

    text = format_digest(digest)
    assert text.startswith(
        "*SentinelStream daily digest · Tue, Dec 8*\n"
        "_Filings and news about watchlist companies first seen since 17:30 ET Mon, Dec 7_"
    )
    assert text.index("*Important*") < text.index("*Worth a look") < text.index("*Other new filings*")
    assert "alert sent 16:31 ET" in text
    assert "AMZN: Form 4 (insider transaction) × 2 · NVDA: Form 144 (insider's planned sale)" in text
    assert "• *NVDA* · 8-K · Item 2.02" in text
    assert (
        "*Health:* SentinelStream checked SEC for new filings 4 times, 3 worked (1 failed); last good check 17:25 ET."
        in text
    )
    assert "Only 4 checks ran where about 288 were due (one every 5 minutes)" in text
    assert "*Other jobs that failed:* ingest_prices (1)" in text
    assert "sent late" not in text

    [(day, start, end, status, attempts, error, message)] = _digests(conn)
    assert (day, start, end, status, attempts, error) == (DAY, NOW - timedelta(hours=24), NOW, "delivered", 1, None)
    assert message["text"] == text
    assert (message["high"], message["worth_a_look"]) == ([EARNINGS], [PRESS])


def test_a_date_already_delivered_is_skipped(connect_app_db) -> None:
    conn = connect_app_db()
    notifier = RecordingNotifier()
    send_daily_digest(_run(conn), conn, notifier=notifier, now=NOW)

    again = send_daily_digest(_run(conn), conn, notifier=notifier, now=NOW + timedelta(hours=1))

    assert again.status == "skipped" and again.meta["message"] == "already_delivered"
    assert len(notifier.digests) == 1


def test_a_quiet_day_is_still_sent(connect_app_db) -> None:
    conn = connect_app_db()
    notifier = RecordingNotifier()

    send_daily_digest(_run(conn), conn, notifier=notifier, now=NOW)

    text = format_digest(notifier.digests[0])
    assert "No new filings or news about watchlist companies since 17:30 ET Mon, Dec 7." in text
    assert "*Health:* SentinelStream did not check SEC for new filings in this window." in text
    assert "SentinelStream did not check for news in this window." in text
    assert "Only 0 checks ran where about 288 were due" in text


def test_a_failed_send_stays_pending_and_the_next_digest_covers_both_days(connect_app_db) -> None:
    conn = connect_app_db()
    notifier = RecordingNotifier()
    send_daily_digest(_run(conn), conn, notifier=notifier, now=NOW - timedelta(days=1))  # Mon delivered
    notifier.failure = "Slack answered HTTP 404: no_service"

    failed = send_daily_digest(_run(conn), conn, notifier=notifier, now=NOW)

    assert failed.status == "failed" and "no_service" in failed.error_message
    assert [(row[3], row[4], row[5]) for row in _digests(conn)][1] == (
        "pending",
        1,
        "Slack answered HTTP 404: no_service",
    )

    # Nobody pressed Run now; Wednesday's digest starts where Monday's ended.
    notifier.failure = None
    send_daily_digest(_run(conn), conn, notifier=notifier, now=NOW + timedelta(days=1))
    rows = _digests(conn)
    assert rows[2][1] == NOW - timedelta(days=1)
    assert [row[3] for row in rows] == ["delivered", "pending", "delivered"]


def test_run_now_the_next_morning_retries_the_failed_digest(connect_app_db) -> None:
    conn = connect_app_db()
    notifier = RecordingNotifier()
    notifier.failure = "Slack request failed: ConnectError"
    send_daily_digest(_run(conn), conn, notifier=notifier, now=NOW)
    notifier.failure = None

    morning = NOW + timedelta(hours=15)  # 08:30 ET Wednesday
    retried = send_daily_digest(_run(conn), conn, notifier=notifier, now=morning)

    assert retried.status == "succeeded"
    [(day, _start, end, status, attempts, error, _message)] = _digests(conn)
    assert (day, end, status, attempts, error) == (DAY, morning, "delivered", 2, None)
    assert "sent late, at 08:30 ET" in format_digest(notifier.digests[0])


def _item(n: int) -> DigestItem:
    return DigestItem(
        f"0001018724-26-{n:06d}",
        ("AMZN",),
        "8-K",
        ("Item 8.01 Other Events <b>",),
        NOW,
        "https://www.sec.gov/x",
    )


def test_numbered_forms_are_called_forms_and_named_ones_keep_their_names() -> None:
    assert [form_label(f) for f in ("4", "4/A", "144", "8-K", "10-Q", "SC 13G")] == [
        "Form 4",
        "Form 4/A",
        "Form 144",
        "8-K",
        "10-Q",
        "SC 13G",
    ]


def test_forms_say_what_they_are_when_known() -> None:
    assert form_with_meaning("4") == "Form 4 (insider transaction)"
    assert form_with_meaning("10-Q") == "10-Q (quarterly report)"
    assert form_with_meaning("SC 13G") == "SC 13G (5%+ shareholder)"
    assert form_with_meaning("424B2") == "424B2"  # not listed: the name alone


def test_health_line_on_a_day_where_every_check_worked() -> None:
    digest = Digest(DAY, NOW - timedelta(days=1), NOW, False, (), (), (), DigestPolls(288, 288, 288, NOW))
    text = format_digest(digest)
    assert "No new filings or news about watchlist companies since 17:30 ET Mon, Dec 7." in text
    assert text.endswith(
        "*Health:* SentinelStream checked SEC for new filings 288 times, all worked; last good check 17:30 ET."
    )


def test_lists_are_capped_and_text_is_escaped() -> None:
    digest = Digest(
        digest_date=DAY,
        window_start=NOW - timedelta(days=1),
        window_end=NOW,
        late=False,
        high=(),
        worth_a_look=tuple(_item(n) for n in range(DIGEST_LINES + 3)),
        counts=(),
        polls=DigestPolls(runs=288, succeeded=288, expected=288, last_succeeded_at=NOW),
    )
    text = format_digest(digest)
    assert text.count("• *AMZN*") == DIGEST_LINES
    assert "_and 3 more on the Events page_" in text
    assert "&lt;b&gt;" in text and "<b>" not in text
    assert "Only" not in text  # a full day of polls is not called out


def test_slack_posts_the_digest_text() -> None:
    posted: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        posted.append(json.loads(request.content))
        return httpx.Response(200, text="ok")

    digest = Digest(DAY, NOW - timedelta(days=1), NOW, False, (), (), (), DigestPolls(0, 0, 288, None))
    notifier = SlackNotifier(
        "https://hooks.slack.com/services/T0/B0/x", transport=httpx.MockTransport(handler), pacer=Pacer(0)
    )
    notifier.send_digest(digest)
    assert posted == [{"text": format_digest(digest), "unfurl_links": False, "unfurl_media": False}]


# --- news (ADR 0032) -------------------------------------------------------------------------------


def test_news_sections_say_what_was_important_and_whether_it_was_sent(connect_app_db, notifier) -> None:
    from alerts.news_importance import MODEL, Answer, Judgement
    from ingestion.news import ingest_news
    from tests.test_news import NBIS_NEWS, FakeFinnhub, _item, _watch
    from tests.test_news import NOW as NEWS_NOW
    from tests.test_news import _run as news_run

    def judge(prompt: str) -> Answer:
        importance = "high" if "Jumps" in prompt else "medium" if "launches" in prompt else "low"
        evidence = {"high": "Multiyear GPU Deal", "medium": "launches", "low": "Nebius"}[importance]
        return Answer(
            judgement=Judgement(
                about_company=True,
                event_type="major_contract_or_partnership" if importance == "high" else "other",
                importance=importance,
                follow_up=False,
                reason="What happened.",
                evidence=evidence,
            ),
            model=MODEL,
        )

    conn = connect_app_db()
    _watch(conn, "NBIS")
    fake = FakeFinnhub({"NBIS": NBIS_NEWS[:2]})
    ingest_news(news_run(conn), conn, finnhub=fake.client(), now=NEWS_NOW, make_scorer=lambda: judge)
    fake.news["NBIS"] = [
        *NBIS_NEWS,
        _item(105, "Nebius launches a new region in Finland", "2026-12-01T16:00:00+00:00"),
        _item(106, "Nebius: three questions for 2027", "2026-12-01T17:00:00+00:00"),
    ]
    ingest_news(news_run(conn), conn, finnhub=fake.client(), now=NEWS_NOW, make_scorer=lambda: judge)
    digest_notifier = RecordingNotifier()

    send_daily_digest(_run(conn), conn, notifier=digest_notifier, now=datetime.now(UTC))

    [digest] = digest_notifier.digests
    jumps = "Nebius Jumps 8% on Multiyear GPU Deal and Expanded Partner Network"
    # Published 15:57 UTC and judged by the 22:00 run: too old to push, and the digest says why.
    assert [(n.headline, n.event, n.delivery, n.delivery_detail) for n in digest.news_high] == [
        (jumps, "Major contract or partnership", "skipped", "published more than 6 hours before it was judged")
    ]
    assert [n.headline for n in digest.news_worth] == ["Nebius launches a new region in Finland"]
    # The low story about Nebius is counted; Vestis names no company and history is never in a digest.
    assert [(c.ticker, c.count) for c in digest.news_counts] == [("NBIS", 1)]
    text = format_digest(digest)
    assert "*Important news* (judged High; each says whether its alert was sent)" in text
    assert (
        f"• *NBIS* · <https://finnhub.io/api/news?id=103|{jumps}> · Major contract or partnership · "
        "alert not sent: published more than 6 hours before it was judged"
    ) in text
    assert "*News worth a look* (judged Medium, not sent as alerts)" in text
    assert "NBIS: 1 story" in text
    assert "No new filings by watchlist companies since" in text  # news, but no filings
    # The news runs here were called directly, so no finished poll run is recorded.
    assert "SentinelStream did not check for news in this window." in text


def test_the_news_poll_has_its_own_health_line() -> None:
    def digest(news_polls: DigestPolls) -> str:
        polls = DigestPolls(288, 288, 288, NOW)
        return format_digest(Digest(DAY, NOW - timedelta(days=1), NOW, False, (), (), (), polls, news_polls=news_polls))

    healthy = digest(DigestPolls(288, 288, 288, NOW))
    assert healthy.endswith(
        "last good check 17:30 ET.\nSentinelStream checked for news 288 times, all worked." + SWITCH
    )
    stopped = digest(DigestPolls(12, 10, 288, NOW, other_statuses={"failed": 2}))
    assert stopped.endswith(
        "SentinelStream checked for news 12 times, 10 worked (2 failed). "
        "About 288 checks were due, so news polling may have stopped." + SWITCH
    )


def _news_item(
    cursor, n: int, *, published: datetime, seen: datetime, precision: str = "second", backfill=False
) -> int:
    cursor.execute(
        "INSERT INTO news_stories (simhash, headline, first_published_at, first_seen_at, known_at, is_backfill) "
        "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (n, f"Story {n}", published, seen, published, backfill),
    )
    story_id = cursor.fetchone()[0]
    cursor.execute(
        "INSERT INTO news_items (provider, provider_id, story_id, requested_symbols, headline, published_at, "
        "time_precision, first_seen_at, known_at, simhash, is_backfill) "
        "VALUES ('finnhub', %s, %s, ARRAY['NVDA'], %s, %s, %s, %s, %s, %s, %s)",
        (str(n), story_id, f"Story {n}", published, precision, seen, published, n, backfill),
    )
    return story_id


def test_the_digest_measures_finnhubs_delay_and_ours_apart(connect_app_db, notifier) -> None:
    """Only our part is held to the 15-minute target; Finnhub's is reported (owner's choice, 4 Dec 2026)."""
    conn = connect_app_db()
    with conn.cursor() as cursor:
        seen = NOW - timedelta(hours=2)
        sent = _news_item(cursor, 1, published=seen - timedelta(minutes=60), seen=seen)
        cursor.execute(
            "INSERT INTO news_deliveries (story_id, channel, ticker, status, delivered_at) "
            "VALUES (%s, 'slack', 'NVDA', 'delivered', %s)",
            (sent, seen + timedelta(seconds=30)),
        )
        _news_item(cursor, 2, published=NOW - timedelta(minutes=300), seen=NOW - timedelta(minutes=280))
        # Out: a time without a clock, history, and an article first seen before the window.
        _news_item(cursor, 3, published=NOW - timedelta(hours=9), seen=NOW - timedelta(hours=3), precision="date")
        _news_item(cursor, 4, published=NOW - timedelta(days=30), seen=NOW - timedelta(hours=3), backfill=True)
        _news_item(cursor, 5, published=NOW - timedelta(days=3), seen=NOW - timedelta(days=2))
    conn.commit()
    digest_notifier = RecordingNotifier()

    send_daily_digest(_run(conn), conn, notifier=digest_notifier, now=NOW)

    [digest] = digest_notifier.digests
    assert digest.news_delay == DigestNewsDelay(
        finnhub_articles=2, finnhub_median_minutes=40.0, alerts_sent=1, our_median_minutes=0.5
    )
    assert (
        "News reached Finnhub a median of 40 minutes after it was published (2 articles). "
        "SentinelStream sent 1 news alert a median of under a minute after first seeing the story."
    ) in format_digest(digest)
    [row] = _digests(conn)
    assert row[6]["news_delay"] == {
        "finnhub_articles": 2,
        "finnhub_median_minutes": 40.0,
        "alerts_sent": 1,
        "our_median_minutes": 0.5,
    }


def test_the_delay_line_says_only_what_was_measured() -> None:
    def text(delay: DigestNewsDelay) -> str:
        polls = DigestPolls(288, 288, 288, NOW)
        return format_digest(
            Digest(DAY, NOW - timedelta(days=1), NOW, False, (), (), (), polls, news_polls=polls, news_delay=delay)
        )

    assert text(DigestNewsDelay(1, 62.4, 0, None)).endswith(
        "all worked.\nNews reached Finnhub a median of 62 minutes after it was published (1 article)." + SWITCH
    )
    assert text(DigestNewsDelay(0, None, 0, None)).endswith("checked for news 288 times, all worked." + SWITCH)
