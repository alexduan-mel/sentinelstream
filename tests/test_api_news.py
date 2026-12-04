"""The Events page's News list (ADR 0032, step 1b): stories from the events index, filtered by company."""

from __future__ import annotations

from ingestion.news import ingest_news
from tests.test_news import NBIS_NEWS, NOW, FakeFinnhub, _item, _run, _watch

AMAZON_DEAL = "Amazon and Nebius sign GPU capacity deal"


def _seed(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn, "NBIS", "AMZN")
    fake = FakeFinnhub({"NBIS": NBIS_NEWS, "AMZN": [_item(201, AMAZON_DEAL, "2026-12-01T12:00:00+00:00")]})
    ingest_news(_run(conn), conn, finnhub=fake.client(), now=NOW)


def _headlines(page: dict) -> list[str]:
    return [story["headline"] for story in page["items"]]


def test_news_needs_a_session(api_client) -> None:
    assert api_client.get("/api/news").status_code == 401


def test_stories_about_a_company_by_default_newest_first(signed_in_client, connect_app_db) -> None:
    _seed(connect_app_db)

    page = signed_in_client.get("/api/news").json()

    # Vestis names no watchlist company, so it has no event and never shows.
    assert _headlines(page) == [
        "Nebius Jumps 8% on Multiyear GPU Deal and Expanded Partner Network",
        AMAZON_DEAL,
        "Nebius expands enterprise access to its AI Cloud through global partner ecosystem",
    ]
    assert page["total"] == 3
    release = page["items"][2]
    assert release["outlets"] == ["Benzinga", "Yahoo"] and release["item_count"] == 2
    assert release["summary"] == "AMSTERDAM -- Nebius (NASDAQ: NBIS) today announced"
    assert release["url"] == "https://finnhub.io/api/news?id=101"
    assert release["published_at"] == "2026-12-01T10:00:00Z"
    assert release["history"] is True  # the ticker's first poll
    assert page["items"][1]["links"] == [
        {"ticker": "AMZN", "confidence": 1.0, "method": "headline_start"},
        {"ticker": "NBIS", "confidence": 0.7, "method": "headline"},
    ]


def test_the_company_filter_and_scope_apply_to_the_same_link(signed_in_client, connect_app_db) -> None:
    _seed(connect_app_db)

    # Nebius leads two stories; the Amazon deal only mentions it.
    about = signed_in_client.get("/api/news", params={"ticker": "nbis"}).json()
    assert AMAZON_DEAL not in _headlines(about) and about["total"] == 2
    mentions = signed_in_client.get("/api/news", params={"ticker": "NBIS", "scope": "all"}).json()
    assert AMAZON_DEAL in _headlines(mentions) and mentions["total"] == 3

    amazon = signed_in_client.get("/api/news", params={"ticker": "AMZN"}).json()
    assert _headlines(amazon) == [AMAZON_DEAL]


def test_pages_and_a_bad_scope(signed_in_client, connect_app_db) -> None:
    _seed(connect_app_db)

    second = signed_in_client.get("/api/news", params={"limit": 2, "offset": 2}).json()
    assert second["total"] == 3 and len(second["items"]) == 1
    assert signed_in_client.get("/api/news", params={"scope": "some"}).status_code == 422


def test_news_never_reaches_the_filings_list(signed_in_client, connect_app_db) -> None:
    _seed(connect_app_db)
    assert signed_in_client.get("/api/filings").json()["total"] == 0


def test_a_judged_story_carries_its_most_important_company_score(signed_in_client, connect_app_db) -> None:
    from tests.test_news_importance import JUMPS, RecordingScorer, _live_news

    conn = connect_app_db()
    _live_news(conn, RecordingScorer())
    # A second, lower score for another company: the most important one is shown.
    with conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO news_scores (story_id, ticker, scorer, version, about_company, event_type, importance, "
            "reason) SELECT story_id, 'NVDA', 'rules', 1, true, 'other', 'low', 'No event word in the headline.' "
            "FROM news_scores"
        )
    conn.commit()

    stories = {s["headline"]: s for s in signed_in_client.get("/api/news").json()["items"]}

    assert stories[JUMPS]["score"] == {
        "ticker": "NBIS",
        "importance": "high",
        "event_type": "major_contract_or_partnership",
        "reason": "Nebius signed a multiyear GPU deal and widened its partner network.",
        "evidence": "Multiyear GPU Deal",
        "scorer": "claude",
        "fallback_reason": None,
    }
    # History is never judged.
    release = "Nebius expands enterprise access to its AI Cloud through global partner ecosystem"
    assert stories[release]["history"] is True and stories[release]["score"] is None


def test_high_only_and_seen_since(signed_in_client, connect_app_db) -> None:
    from datetime import UTC, datetime, timedelta

    from tests.test_news_importance import JUMPS, RecordingScorer, _live_news

    _live_news(connect_app_db(), RecordingScorer())  # 103 judged High for NBIS; the rest is history or unlinked

    high = signed_in_client.get("/api/news", params={"importance": "high"}).json()
    assert _headlines(high) == [JUMPS] and high["total"] == 1
    # High for NBIS, not for AMZN: the filter applies to the chosen company's score.
    assert signed_in_client.get("/api/news", params={"importance": "high", "ticker": "AMZN"}).json()["total"] == 0

    from ingestion.market_calendar import NEW_YORK

    today = datetime.now(UTC).astimezone(NEW_YORK).date()  # seen_since is a New York date
    since_today = signed_in_client.get("/api/news", params={"importance": "high", "seen_since": today}).json()
    assert since_today["total"] == 1
    tomorrow = today + timedelta(days=2)
    assert signed_in_client.get("/api/news", params={"seen_since": tomorrow}).json()["total"] == 0
    assert signed_in_client.get("/api/news", params={"importance": "medium"}).status_code == 422


def test_the_newest_score_is_the_current_one(signed_in_client, connect_app_db) -> None:
    """A stricter prompt can lower a story judged High before; the High filter and the score follow it."""
    from tests.test_news_importance import JUMPS, RecordingScorer, _live_news

    conn = connect_app_db()
    _live_news(conn, RecordingScorer())  # 103 judged High for NBIS
    with conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO news_scores (story_id, ticker, scorer, version, about_company, event_type, importance, "
            "follow_up, reason, evidence) SELECT story_id, ticker, 'claude', version + 1, true, "
            "'major_contract_or_partnership', 'medium', false, 'Only a report of a deal.', evidence FROM news_scores"
        )
    conn.commit()

    assert signed_in_client.get("/api/news", params={"importance": "high"}).json()["total"] == 0
    stories = {s["headline"]: s for s in signed_in_client.get("/api/news").json()["items"]}
    assert stories[JUMPS]["score"]["importance"] == "medium"
