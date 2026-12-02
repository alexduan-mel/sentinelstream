"""Watchlist news from Finnhub (ADR 0032, step 1): client, grouping, linking, times and storage."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from ingestion.finnhub_client import FinnhubClient, FinnhubConfigurationError, FinnhubError, api_key_from_env
from ingestion.http import Pacer
from ingestion.news import (
    Article,
    Company,
    derive_names,
    hamming,
    ingest_news,
    known_at,
    link_article,
    parse_article,
    simhash,
    time_precision,
)
from orchestration.task_runs import TaskRun, enqueue_run

KEY = "test-finnhub-key"
NOW = datetime(2026, 12, 1, 22, 0, tzinfo=UTC)
RELEASE = "Nebius expands enterprise access to its AI Cloud through global partner ecosystem"


def _ts(text: str) -> int:
    return int(datetime.fromisoformat(text).timestamp())


def _item(item_id: int, headline: str, at: str, *, summary: str = "", source: str = "Yahoo", related: str = "") -> dict:
    return {
        "id": item_id,
        "headline": headline,
        "summary": summary,
        "source": source,
        "category": "company",
        "url": f"https://finnhub.io/api/news?id={item_id}",
        "datetime": _ts(at),
        "related": related,
        "image": "",
    }


def _article(headline: str, summary: str | None = None) -> Article:
    return parse_article(
        {"id": 1, "headline": headline, "summary": summary, "datetime": _ts("2026-12-01T10:00:01+00:00")}
    )


# --- pure functions --------------------------------------------------------------------------------


def test_time_precision_and_known_at() -> None:
    seen = datetime(2026, 12, 1, 10, 4, tzinfo=UTC)
    precise = datetime(2026, 12, 1, 10, 0, 7, tzinfo=UTC)
    minute = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    midnight = datetime(2026, 12, 1, tzinfo=UTC)
    assert [time_precision(t) for t in (precise, minute, midnight)] == ["second", "minute", "date"]

    assert known_at(precise, seen, "second", is_backfill=False) == precise
    # A publish time after we first saw it can't move known_at later.
    assert known_at(seen + timedelta(hours=1), seen, "second", is_backfill=False) == seen
    # Midnight is a date without a time: live news is known when seen, backfill at the end of the day.
    assert known_at(midnight, seen, "date", is_backfill=False) == seen
    assert known_at(midnight, seen, "date", is_backfill=True) == midnight + timedelta(days=1)


def test_articles_without_id_headline_or_time_are_rejected() -> None:
    base = {"id": 7, "headline": "Nvidia news", "datetime": _ts("2026-12-01T10:00:00+00:00")}
    assert parse_article(base) is not None
    assert parse_article({**base, "id": None}) is None
    assert parse_article({**base, "headline": "  "}) is None
    assert parse_article({**base, "datetime": 0}) is None
    assert parse_article({**base, "datetime": "yesterday"}) is None


def test_simhash_groups_copies_but_not_rewrites() -> None:
    release = simhash(RELEASE)
    assert hamming(release, simhash(RELEASE.upper() + "!")) == 0  # case and punctuation don't matter
    for rewrite in (
        "Nebius Expands Global AI Cloud Partner Network to Broaden Enterprise Access to NVIDIA",
        "Nebius Stocks Jump 12.54% on Multiyear GPU Deal and Partner Expansion",
        "Nebius Group (NBIS) Opens AI Cloud Sales to Partners Worldwide",
    ):
        assert hamming(release, simhash(rewrite)) > 10, rewrite
    assert -(2**63) <= release < 2**63  # fits a Postgres BIGINT


COMPANIES = [
    Company("NVDA", ("NVIDIA",)),
    Company("AMZN", ("Amazon", "AWS", "Amazon Web Services")),
    Company("ANT", ("Anthropic",)),
]


def _links(headline: str, summary: str | None = None) -> dict[str, tuple[float, str]]:
    article = _article(headline, summary)
    return {
        link.ticker: (link.confidence, link.method)
        for company in COMPANIES
        if (link := link_article(article, company)) is not None
    }


def test_links_follow_where_the_company_is_named() -> None:
    assert _links("Amazon.com, Inc. Announces Proposed Offering of $13 Billion Convertible Senior Notes") == {
        "AMZN": (1.00, "headline_start")
    }
    assert _links("Exclusive: Nvidia plays nice with Washington") == {"NVDA": (1.00, "headline_start")}
    # A company name followed by a colon is the subject, not a label to strip.
    assert _links("Nvidia: three questions for 2027") == {"NVDA": (1.00, "headline_start")}
    assert _links("“AWS Expands AI Push With New Customer Service Tools”") == {"AMZN": (1.00, "headline_start")}
    assert _links("Chip stocks rally; $NVDA leads") == {"NVDA": (1.00, "cashtag")}
    assert _links("Stock Market Today: Dow Up As Amazon Unveils Open AI Model") == {"AMZN": (0.70, "headline")}
    assert _links("S&P 500 Gains — AMD, NVDA, TSLA In Focus") == {"NVDA": (0.70, "headline")}
    assert _links("Vestis Corporation Q4 2026 Earnings Call Summary", "Mentions Nvidia once") == {
        "NVDA": (0.40, "summary")
    }
    # Names inside other words don't count, nor does a lowercase "ant".
    assert _links("Antitrust worries weigh on chipmakers; an ant colony study") == {}
    # One headline can be about two watchlist companies.
    assert _links("Anthropic and Amazon expand partnership") == {
        "ANT": (1.00, "headline_start"),
        "AMZN": (0.70, "headline"),
    }


def test_names_are_derived_from_the_registered_name() -> None:
    assert derive_names("NVIDIA CORP") == ("NVIDIA",)
    assert derive_names("AMAZON COM INC") == ("AMAZON",)
    assert derive_names("Nebius Group N.V.") == ("Nebius",)
    assert derive_names("Anthropic, PBC") == ("Anthropic",)
    assert derive_names(None) == ()
    assert derive_names("X Inc") == ()  # too short to match safely


# --- client ----------------------------------------------------------------------------------------


class FakeFinnhub:
    def __init__(self, news: dict[str, list[dict]] | None = None) -> None:
        self.news = news or {}
        self.failing: set[str] = set()
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        symbol = request.url.params["symbol"]
        if symbol in self.failing:
            return httpx.Response(500, text="boom")
        return httpx.Response(200, json=self.news.get(symbol, []))

    def client(self) -> FinnhubClient:
        return FinnhubClient(KEY, transport=httpx.MockTransport(self.handler), pacer=Pacer(0), base_delay=0)


def test_the_key_goes_in_a_header_never_the_url() -> None:
    fake = FakeFinnhub({"NVDA": [_item(1, "Nvidia news", "2026-12-01T10:00:00+00:00")]})
    with fake.client() as client:
        items, raw = client.company_news_raw("NVDA", NOW.date() - timedelta(days=1), NOW.date())

    [request] = fake.requests
    assert request.headers["X-Finnhub-Token"] == KEY
    assert KEY not in str(request.url) and KEY not in raw.url
    assert dict(request.url.params) == {"symbol": "NVDA", "from": "2026-11-30", "to": "2026-12-01"}
    assert [i["id"] for i in items] == [1] and json.loads(raw.body) == items


def test_client_errors_are_clear_and_never_show_the_key(monkeypatch) -> None:
    def respond(response: httpx.Response) -> FinnhubClient:
        return FinnhubClient(KEY, transport=httpx.MockTransport(lambda _r: response), pacer=Pacer(0), base_delay=0)

    with pytest.raises(FinnhubError, match="HTTP 401.*Check FINNHUB_API_KEY") as excinfo:
        respond(httpx.Response(401, text=f"bad token {KEY}")).company_news_raw("NVDA", NOW.date(), NOW.date())
    assert KEY not in str(excinfo.value)
    with pytest.raises(FinnhubError, match="not a list"):
        respond(httpx.Response(200, json={"error": "x"})).company_news_raw("NVDA", NOW.date(), NOW.date())

    monkeypatch.delenv("FINNHUB_API_KEY", raising=False)
    with pytest.raises(FinnhubConfigurationError, match="FINNHUB_API_KEY is not set"):
        api_key_from_env()


# --- storing (against Postgres) ----------------------------------------------------------------------


def _watch(conn, *symbols: str) -> None:
    with conn.cursor() as cursor:
        cursor.execute(
            "UPDATE instruments SET onboarding_status = 'backfilling', filer_type = 'domestic', "
            "cik = lpad(id::text, 10, '0') WHERE symbol = ANY(%s)",
            (list(symbols),),
        )
    conn.commit()


def _run(conn, run_mode: str = "scheduled") -> TaskRun:
    run_id = enqueue_run(conn, "ingest_news", trigger_source="test", run_mode=run_mode, requested_by="pytest")
    conn.commit()
    return TaskRun(run_id, "ingest_news", "t", "test", run_mode, "pytest", [], None, False, {})


def _rows(conn, query: str, params: tuple = ()) -> list[tuple]:
    with conn.cursor() as cursor:
        cursor.execute(query, params)
        rows = cursor.fetchall()
    conn.rollback()
    return rows


NBIS_NEWS = [
    _item(101, RELEASE, "2026-12-01T10:00:00+00:00", summary="AMSTERDAM -- Nebius (NASDAQ: NBIS) today announced"),
    _item(
        102,
        RELEASE,
        "2026-12-01T10:02:13+00:00",
        source="Benzinga",
        summary="AMSTERDAM (BUSINESS WIRE) -- Nebius today announced",
    ),
    _item(103, "Nebius Jumps 8% on Multiyear GPU Deal and Expanded Partner Network", "2026-12-01T15:57:14+00:00"),
    _item(104, "Vestis Corporation Q4 2026 Earnings Call Summary", "2026-12-01T21:49:52+00:00", related="NBIS"),
]


def test_first_poll_is_history_then_new_articles_are_news(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn, "NBIS")
    fake = FakeFinnhub({"NBIS": NBIS_NEWS[:2]})

    first = ingest_news(_run(conn), conn, finnhub=fake.client(), now=NOW)

    assert first.status == "succeeded" and first.inserted_count == 2
    assert _rows(conn, "SELECT DISTINCT is_backfill FROM news_items") == [(True,)]

    fake.news["NBIS"] = NBIS_NEWS  # two more arrive
    second = ingest_news(_run(conn), conn, finnhub=fake.client(), now=NOW)

    assert (second.fetched_count, second.inserted_count, second.deduped_count) == (4, 2, 2)
    live = _rows(conn, "SELECT provider_id FROM news_items WHERE NOT is_backfill ORDER BY provider_id")
    assert live == [("103",), ("104",)]


def test_copies_share_a_story_and_only_named_companies_get_events(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn, "NBIS", "AMZN")
    amzn_story = _item(201, "Amazon and Nebius sign GPU capacity deal", "2026-12-01T12:00:00+00:00")
    fake = FakeFinnhub({"NBIS": NBIS_NEWS, "AMZN": [amzn_story]})

    ingest_news(_run(conn), conn, finnhub=fake.client(), now=NOW)

    stories = _rows(
        conn,
        "SELECT headline, item_count, outlet_count, first_published_at FROM news_stories ORDER BY first_published_at",
    )
    assert [(h, n, o) for h, n, o, _ in stories] == [
        (RELEASE, 2, 2),  # Yahoo and Benzinga copies of the release
        ("Amazon and Nebius sign GPU capacity deal", 1, 1),
        ("Nebius Jumps 8% on Multiyear GPU Deal and Expanded Partner Network", 1, 1),
        ("Vestis Corporation Q4 2026 Earnings Call Summary", 1, 1),
    ]
    assert stories[0][3] == datetime(2026, 12, 1, 10, 0, tzinfo=UTC)

    links = _rows(
        conn,
        "SELECT s.headline, l.ticker, l.link_confidence::float, l.method FROM news_links l "
        "JOIN news_stories s ON s.id = l.story_id ORDER BY s.first_published_at, l.ticker",
    )
    assert links == [
        (RELEASE, "NBIS", 1.0, "headline_start"),
        ("Amazon and Nebius sign GPU capacity deal", "AMZN", 1.0, "headline_start"),
        ("Amazon and Nebius sign GPU capacity deal", "NBIS", 0.7, "headline"),
        ("Nebius Jumps 8% on Multiyear GPU Deal and Expanded Partner Network", "NBIS", 1.0, "headline_start"),
    ]  # Vestis: Finnhub listed it under NBIS, but it never names Nebius, so no link and no event

    events = _rows(
        conn,
        "SELECT e.source, e.event_type, e.ticker, e.link_confidence::float, e.known_at FROM events e "
        "JOIN news_stories s ON s.id::text = e.payload_ref ORDER BY s.first_published_at, e.ticker",
    )
    assert [(src, kind) for src, kind, *_ in events] == [("finnhub", "news")] * 4
    assert [(t, c) for _, _, t, c, _ in events] == [("NBIS", 1.0), ("AMZN", 1.0), ("NBIS", 0.7), ("NBIS", 1.0)]
    assert events[0][4] == datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    # News never reaches the filings list or the digest's filing sections in step 1.
    assert _rows(conn, "SELECT count(*) FROM events WHERE source = 'sec'") == [(0,)]


def test_a_rerun_adds_nothing_and_notes_a_second_ticker(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn, "NBIS", "NVDA")
    fake = FakeFinnhub({"NBIS": NBIS_NEWS})
    ingest_news(_run(conn), conn, finnhub=fake.client(), now=NOW)
    counts = _rows(conn, "SELECT (SELECT count(*) FROM news_items), (SELECT count(*) FROM events)")

    fake.news["NVDA"] = [NBIS_NEWS[2]]  # the same article, now also listed under NVDA
    again = ingest_news(_run(conn), conn, finnhub=fake.client(), now=NOW)

    assert again.inserted_count == 0
    assert _rows(conn, "SELECT (SELECT count(*) FROM news_items), (SELECT count(*) FROM events)") == counts
    assert _rows(conn, "SELECT requested_symbols FROM news_items WHERE provider_id = '103'") == [(["NBIS", "NVDA"],)]


def test_responses_are_kept_unchanged_and_items_point_at_them(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn, "NBIS")
    ingest_news(_run(conn), conn, finnhub=FakeFinnhub({"NBIS": NBIS_NEWS}).client(), now=NOW)

    [(raw_id, source, kind, subject, url)] = _rows(conn, "SELECT id, source, kind, subject, url FROM raw_items")
    assert (source, kind, subject) == ("finnhub", "company_news", "NBIS")
    assert KEY not in url
    assert _rows(conn, "SELECT DISTINCT raw_item_id FROM news_items") == [(raw_id,)]


def test_a_failing_ticker_makes_the_run_partial(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn, "NBIS", "NVDA")
    fake = FakeFinnhub({"NBIS": NBIS_NEWS})
    fake.failing.add("NVDA")

    result = ingest_news(_run(conn), conn, finnhub=fake.client(), now=NOW)

    assert result.status == "partial"
    assert "NVDA" in result.error_message and "HTTP 500" in result.error_message
    assert result.meta["tickers"]["NBIS"]["new"] == 4


def test_the_time_budget_leaves_the_rest_for_the_next_run(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn, "AMZN", "NBIS", "NVDA")
    ticks = iter([0.0, 1.0, 31.0])  # start, before AMZN, before NBIS: over budget

    result = ingest_news(_run(conn), conn, finnhub=FakeFinnhub().client(), now=NOW, clock=lambda: next(ticks))

    assert result.status == "succeeded"
    assert list(result.meta["tickers"]) == ["AMZN"]
    assert result.meta["deferred"] == ["NBIS", "NVDA"]


def test_no_watched_tickers_is_a_quiet_success(connect_app_db) -> None:
    conn = connect_app_db()
    result = ingest_news(_run(conn), conn, finnhub=FakeFinnhub().client(), now=NOW)
    assert result.status == "succeeded" and result.meta["message"] == "no_watchlist_equities"
