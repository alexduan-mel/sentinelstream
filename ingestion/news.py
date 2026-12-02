"""``ingest_news``: watchlist news from Finnhub, grouped into stories and linked to tickers (ADR 0032).

Every 5 minutes, on the alerts queue, for each watchlist ticker it asks Finnhub for the news dated
yesterday to today (New York dates). Results come newest first, so the cap of about 250 per request
never hides a new article. For each ticker, in one transaction:

1. The response is kept unchanged in ``raw_items`` (ADR 0030).
2. Articles not stored yet become ``news_items``. Each joins the story whose headline SimHash is
   within ``SIMHASH_BITS`` bits, among stories published within ``STORY_WINDOW``, or starts a new
   one. That groups copies (the same release or wire story at several outlets); different write-ups
   of an event stay separate stories. Only the headline is hashed: copies often differ in their
   summaries ("(BUSINESS WIRE)" added, a sentence cut), which would push them apart.
3. Each new article is linked to every watchlist company it names, with a confidence: 1.00 when
   the headline starts with the company's name or carries ``$TICKER``, 0.70 when the headline names
   it elsewhere, 0.40 when only the summary does. Finnhub's ``related`` field just repeats the ticker
   asked for, so it is not used.
4. Each story and linked ticker gets an ``events`` row (ADR 0029).

Times: ``published_at`` is Finnhub's ``datetime``; ``known_at`` is the earlier of that and when the
article was first seen. A time of exactly midnight UTC is a date without a time, so a live article
is known when first seen and a backfilled one at the end of that day: late, never early.

After storing, it judges new stories about a company (``alerts.news_importance``) and pushes the
important ones to Slack behind the owner's off switch (``alerts.news_push``).

A ticker's first poll stores what it finds as backfill, as the SEC poll does, so a new ticker's
recent news is history rather than news. The run stops starting new tickers after ``TIME_BUDGET``,
so it never holds the SEC poll for long; the rest wait for the next run.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from psycopg2.extensions import connection as Connection

from alerts import slack
from alerts.news_importance import Scorer, claude_scorer, score_news
from alerts.news_push import deliver_news
from alerts.notifier import Notifier
from ingestion.events import NEWS, NEWS_SOURCE
from ingestion.finnhub_client import FinnhubClient, FinnhubError
from ingestion.market_calendar import NEW_YORK
from ingestion.raw import buffer_raw
from orchestration.task_runs import RunResult, TaskRun

LOGGER = logging.getLogger(__name__)

TASK_ID = "ingest_news"
PROVIDER = "finnhub"
RAW_KIND = "company_news"
SIMHASH_BITS = 3
STORY_WINDOW = timedelta(hours=48)
TIME_BUDGET = 30.0  # seconds; the run shares the alerts queue with the SEC poll (ADR 0032)

_MASK = (1 << 64) - 1
_WORD = re.compile(r"[a-z0-9]+")
# "Exclusive: Nvidia ..." or "UPDATE 2-Amazon ...": a short label before the subject.
_LEADING_LABEL = re.compile(r"^\s*(?:[A-Za-z]+(?:\s+[A-Za-z0-9]+){0,2}\s*:|update\s*\d*\s*-)\s*", re.IGNORECASE)
_LEADING_PUNCTUATION = re.compile(r"^[\s\"'“‘(\[]+")
_SUFFIX = re.compile(
    r"[\s,.]+(?:inc|corp|corporation|co|com|company|ltd|limited|plc|n\.?v|s\.?a|holdings?|group|pbc|class\s+[a-z])\.?$",
    re.IGNORECASE,
)


# --- articles --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Article:
    provider_id: str
    headline: str
    summary: str | None
    outlet: str | None
    category: str | None
    url: str | None
    published_at: datetime
    time_precision: str

    @property
    def text(self) -> str:
        return f"{self.headline} {self.summary or ''}".strip()


def time_precision(published_at: datetime) -> str:
    """'date' for exactly midnight UTC (a date without a time), else 'minute' or 'second'."""
    stamp = published_at.astimezone(UTC)
    if (stamp.hour, stamp.minute, stamp.second, stamp.microsecond) == (0, 0, 0, 0):
        return "date"
    return "minute" if stamp.second == 0 else "second"


def known_at(published_at: datetime, first_seen_at: datetime, precision: str, *, is_backfill: bool) -> datetime:
    """When the article became public, never later than we can be sure of it (ground rule 2)."""
    if precision == "date":
        return published_at + timedelta(days=1) if is_backfill else first_seen_at
    return min(published_at, first_seen_at)


def parse_article(item: dict[str, Any]) -> Article | None:
    """An article from one Finnhub item, or None if it lacks an id, a headline or a valid time."""
    provider_id = item.get("id")
    headline = (item.get("headline") or "").strip()
    stamp = item.get("datetime")
    if provider_id in (None, "") or not headline or not isinstance(stamp, int | float) or stamp <= 0:
        return None
    published_at = datetime.fromtimestamp(int(stamp), UTC)

    def text(key: str) -> str | None:
        value = item.get(key)
        if not isinstance(value, str):
            return None
        return value.strip() or None

    return Article(
        provider_id=str(provider_id),
        headline=headline,
        summary=text("summary"),
        outlet=text("source"),
        category=text("category"),
        url=text("url"),
        published_at=published_at,
        time_precision=time_precision(published_at),
    )


# --- grouping --------------------------------------------------------------------------------------


def simhash(text: str) -> int:
    """64-bit SimHash of the text's word pairs, as a signed integer (Postgres BIGINT)."""
    words = _WORD.findall(text.lower())
    features = [" ".join(pair) for pair in zip(words, words[1:], strict=False)] or words
    weights = [0] * 64
    for feature in features:
        value = int.from_bytes(hashlib.blake2b(feature.encode(), digest_size=8).digest(), "big")
        for bit in range(64):
            weights[bit] += 1 if value >> bit & 1 else -1
    result = sum(1 << bit for bit in range(64) if weights[bit] > 0)
    return result - (1 << 64) if result >= 1 << 63 else result


def hamming(a: int, b: int) -> int:
    return ((a ^ b) & _MASK).bit_count()


# --- linking ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Company:
    symbol: str
    names: tuple[str, ...]


@dataclass(frozen=True)
class Link:
    ticker: str
    confidence: float
    method: str


def derive_names(name: str | None) -> tuple[str, ...]:
    """Names to match for a company without ``news_names``: its registered name, suffixes removed."""
    if not name:
        return ()
    short = name.strip()
    while (trimmed := _SUFFIX.sub("", short)) != short:
        short = trimmed
    return (short,) if len(short) >= 3 else ()


def _names_pattern(names: tuple[str, ...]) -> re.Pattern[str] | None:
    if not names:
        return None
    alternatives = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    return re.compile(rf"(?<![A-Za-z0-9])(?:{alternatives})(?![A-Za-z])", re.IGNORECASE)


def link_article(article: Article, company: Company) -> Link | None:
    """How surely the article is about ``company``, from where its names appear; None if nowhere."""
    names = _names_pattern(company.names)
    cashtag = re.compile(rf"\${re.escape(company.symbol)}(?![A-Za-z])", re.IGNORECASE)
    ticker = re.compile(rf"(?<![A-Za-z$]){re.escape(company.symbol)}(?![A-Za-z])")
    headline = article.headline
    # "Exclusive: Nvidia ..." leads with Nvidia once the label is off; "Nvidia: what next" leads with it
    # before, since the label pattern would take the name itself for a label.
    opening = _LEADING_PUNCTUATION.sub("", headline)
    subject = _LEADING_PUNCTUATION.sub("", _LEADING_LABEL.sub("", headline, count=1))
    if names is not None and (names.match(opening) or names.match(subject)):
        return Link(company.symbol, 1.00, "headline_start")
    if cashtag.search(article.text):
        return Link(company.symbol, 1.00, "cashtag")
    if (names is not None and names.search(headline)) or ticker.search(headline):
        return Link(company.symbol, 0.70, "headline")
    if article.summary and ((names is not None and names.search(article.summary)) or ticker.search(article.summary)):
        return Link(company.symbol, 0.40, "summary")
    return None


# --- storing ---------------------------------------------------------------------------------------


@dataclass
class _Story:
    id: int
    simhash: int
    published_at: datetime


def watchlist_companies(conn: Connection) -> list[Company]:
    """Every active watchlist equity, for linking: an article can name a company it wasn't asked for."""
    with conn.cursor() as cursor:
        cursor.execute("""
            SELECT symbol, name, news_names FROM instruments
            WHERE active AND asset_type = 'equity' AND role = 'watchlist'
            ORDER BY symbol
            """)
        rows = cursor.fetchall()
    conn.commit()
    return [
        Company(symbol, tuple(news_names) if news_names else derive_names(name)) for symbol, name, news_names in rows
    ]


def watch_symbols(conn: Connection, tickers: list[str]) -> list[str]:
    """The tickers to ask about: active watchlist equities onboarding has started, narrowed to ``tickers``."""
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT symbol FROM instruments
            WHERE active AND asset_type = 'equity' AND role = 'watchlist'
              AND onboarding_status IN ('backfilling', 'ready')
              AND (cardinality(%(tickers)s::text[]) = 0 OR symbol = ANY(%(tickers)s::text[]))
            ORDER BY symbol
            """,
            {"tickers": tickers},
        )
        rows = [row[0] for row in cursor.fetchall()]
    conn.commit()
    return rows


def _has_news(cursor, symbol: str) -> bool:
    cursor.execute(
        "SELECT EXISTS (SELECT 1 FROM news_items WHERE provider = %s AND %s = ANY(requested_symbols))",
        (PROVIDER, symbol),
    )
    return bool(cursor.fetchone()[0])


def _recent_stories(cursor, articles: list[Article]) -> list[_Story]:
    earliest = min(a.published_at for a in articles) - STORY_WINDOW
    latest = max(a.published_at for a in articles) + STORY_WINDOW
    cursor.execute(
        "SELECT id, simhash, first_published_at FROM news_stories WHERE first_published_at BETWEEN %s AND %s",
        (earliest, latest),
    )
    return [_Story(story_id, value, published) for story_id, value, published in cursor.fetchall()]


def _matching_story(stories: list[_Story], value: int, published_at: datetime) -> _Story | None:
    best: tuple[int, _Story] | None = None
    for story in stories:
        if abs(story.published_at - published_at) > STORY_WINDOW:
            continue
        distance = hamming(story.simhash, value)
        if distance <= SIMHASH_BITS and (best is None or distance < best[0]):
            best = (distance, story)
    return best[1] if best else None


@dataclass
class _Stored:
    new_items: int = 0
    new_stories: int = 0
    known_items: int = 0
    invalid: int = 0
    links: int = 0
    events: int = 0


def store_articles(
    conn: Connection,
    symbol: str,
    items: list[dict[str, Any]],
    *,
    companies: list[Company],
    raw_item_id: int | None,
    first_seen_at: datetime,
    is_backfill: bool,
    task_run_id: int | None,
) -> _Stored:
    """Store one ticker's response without committing: new items, their stories, links and events."""
    stored = _Stored()
    articles: dict[str, Article] = {}
    for item in items:
        article = parse_article(item)
        if article is None:
            stored.invalid += 1
        else:
            articles.setdefault(article.provider_id, article)
    if not articles:
        return stored

    with conn.cursor() as cursor:
        backfill = is_backfill or not _has_news(cursor, symbol)
        cursor.execute(
            "SELECT provider_id FROM news_items WHERE provider = %s AND provider_id = ANY(%s)",
            (PROVIDER, list(articles)),
        )
        known = {row[0] for row in cursor.fetchall()}
        stored.known_items = len(known)
        if known:
            # Seen before under another ticker: note that this ticker's news lists it too.
            cursor.execute(
                """
                UPDATE news_items SET requested_symbols = array_append(requested_symbols, %s)
                WHERE provider = %s AND provider_id = ANY(%s) AND NOT %s = ANY(requested_symbols)
                """,
                (symbol, PROVIDER, list(known), symbol),
            )
        new = sorted((a for a in articles.values() if a.provider_id not in known), key=lambda a: a.published_at)
        if not new:
            return stored
        stories = _recent_stories(cursor, new)
        touched: set[int] = set()
        for article in new:
            value = simhash(article.headline)
            item_known_at = known_at(article.published_at, first_seen_at, article.time_precision, is_backfill=backfill)
            story = _matching_story(stories, value, article.published_at)
            if story is None:
                cursor.execute(
                    """
                    INSERT INTO news_stories (simhash, headline, first_published_at, first_seen_at, known_at,
                                              is_backfill, task_run_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (
                        value,
                        article.headline,
                        article.published_at,
                        first_seen_at,
                        item_known_at,
                        backfill,
                        task_run_id,
                    ),
                )
                story = _Story(cursor.fetchone()[0], value, article.published_at)
                stories.append(story)
                stored.new_stories += 1
            cursor.execute(
                """
                INSERT INTO news_items (provider, provider_id, story_id, requested_symbols, headline, summary, outlet,
                                        category, url, published_at, time_precision, first_seen_at, known_at,
                                        simhash, is_backfill, raw_item_id, task_run_id)
                VALUES (%s, %s, %s, ARRAY[%s], %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    PROVIDER,
                    article.provider_id,
                    story.id,
                    symbol,
                    article.headline,
                    article.summary,
                    article.outlet,
                    article.category,
                    article.url,
                    article.published_at,
                    article.time_precision,
                    first_seen_at,
                    item_known_at,
                    value,
                    backfill,
                    raw_item_id,
                    task_run_id,
                ),
            )
            stored.new_items += 1
            touched.add(story.id)
            cursor.execute(
                """
                UPDATE news_stories SET
                    item_count = (SELECT count(*) FROM news_items WHERE story_id = %(story)s),
                    outlet_count = (SELECT count(DISTINCT coalesce(outlet, '')) FROM news_items
                                    WHERE story_id = %(story)s),
                    first_published_at = LEAST(first_published_at, %(published)s),
                    known_at = LEAST(known_at, %(known)s),
                    updated_at = NOW()
                WHERE id = %(story)s
                """,
                {"story": story.id, "published": article.published_at, "known": item_known_at},
            )
            for company in companies:
                link = link_article(article, company)
                if link is None:
                    continue
                cursor.execute(
                    """
                    INSERT INTO news_links (story_id, ticker, link_confidence, method, first_seen_at, task_run_id)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (story_id, ticker) DO UPDATE SET
                        method = CASE WHEN EXCLUDED.link_confidence > news_links.link_confidence
                                      THEN EXCLUDED.method ELSE news_links.method END,
                        link_confidence = GREATEST(news_links.link_confidence, EXCLUDED.link_confidence)
                    """,
                    (story.id, link.ticker, link.confidence, link.method, first_seen_at, task_run_id),
                )
                stored.links += 1
        stored.events = _record_news_events(cursor, sorted(touched), task_run_id)
    return stored


def _record_news_events(cursor, story_ids: list[int], task_run_id: int | None) -> int:
    """One ``events`` row per story and linked ticker (ADR 0029); a rerun only raises confidence or
    moves times earlier. First seen is when the ticker's link was made, for the digest's window."""
    if not story_ids:
        return 0
    cursor.execute(
        f"""
        INSERT INTO events (source, event_type, payload_ref, ticker, link_confidence, published_at, first_seen_at,
                            known_at, is_backfill, task_run_id)
        SELECT '{NEWS_SOURCE}', '{NEWS}', s.id::text, l.ticker, l.link_confidence, s.first_published_at,
               l.first_seen_at, s.known_at, s.is_backfill, %s
        FROM news_links l
        JOIN news_stories s ON s.id = l.story_id
        WHERE s.id = ANY(%s)
        ORDER BY s.id, l.ticker
        ON CONFLICT (source, payload_ref, ticker) DO UPDATE SET
            link_confidence = EXCLUDED.link_confidence,
            published_at = LEAST(events.published_at, EXCLUDED.published_at),
            known_at = LEAST(events.known_at, EXCLUDED.known_at)
        """,
        (task_run_id, story_ids),
    )
    return cursor.rowcount


# --- the task --------------------------------------------------------------------------------------


def ingest_news(
    run: TaskRun,
    conn: Connection,
    *,
    finnhub: FinnhubClient | None = None,
    now: datetime | None = None,
    clock: Callable[[], float] = time.monotonic,
    make_scorer: Callable[[], Scorer] = claude_scorer,
    daily_limit: int | None = None,
    notifier: Notifier | None = None,
) -> RunResult:
    symbols = watch_symbols(conn, run.tickers)
    meta: dict[str, Any] = {"errors": [], "tickers": {}}
    if run.tickers:
        meta["unknown_tickers"] = sorted(set(run.tickers) - set(symbols))
    if not symbols:
        return RunResult(status="succeeded", meta={**meta, "message": "no_watchlist_equities"})

    today = (now or datetime.now(UTC)).astimezone(NEW_YORK).date()
    date_from: date = today - timedelta(days=1)
    companies = watchlist_companies(conn)
    client = finnhub or FinnhubClient.from_env()
    started = clock()
    attempted = failed = fetched = inserted = 0
    try:
        for symbol in symbols:
            if clock() - started > TIME_BUDGET:
                meta["deferred"] = symbols[symbols.index(symbol) :]
                break
            attempted += 1
            try:
                items, raw = client.company_news_raw(symbol, date_from, today)
            except FinnhubError as exc:
                failed += 1
                meta["errors"].append(f"{symbol}: {exc}")
                continue
            try:
                raw_id = buffer_raw(conn, raw, source=PROVIDER, kind=RAW_KIND, subject=symbol, task_run_id=run.id)
                stored = store_articles(
                    conn,
                    symbol,
                    items,
                    companies=companies,
                    raw_item_id=raw_id,
                    first_seen_at=raw.fetched_at,
                    is_backfill=run.run_mode == "backfill",
                    task_run_id=run.id,
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            fetched += len(items)
            inserted += stored.new_items
            meta["tickers"][symbol] = {
                "fetched": len(items),
                "new": stored.new_items,
                "new_stories": stored.new_stories,
                "links": stored.links,
                "invalid": stored.invalid,
            }
    finally:
        if finnhub is None:
            client.close()

    # Judge the new stories about each company with what is left of the budget (ADR 0032, step 2).
    scoring = score_news(
        conn,
        now=now or datetime.now(UTC),
        time_left=lambda: TIME_BUDGET - (clock() - started),
        make_scorer=make_scorer,
        daily_limit=daily_limit,
        task_run_id=run.id,
    )
    meta["scoring"] = scoring.as_meta()
    if scoring.config_error:
        # The news is stored and judged by rules, but someone should fix the setting.
        attempted += 1
        failed += 1
        meta["errors"].append(scoring.config_error)

    # Push what was judged important to Slack, behind the off switch (ADR 0032, step 3a).
    delivery = deliver_news(
        conn,
        channel=slack.CHANNEL,
        make_notifier=slack.SlackNotifier.from_env if notifier is None else lambda: notifier,
        run_id=run.id,
        now=now,
    )
    meta["news_alerts"] = delivery.as_meta()
    if delivery.errors:
        attempted += 1
        failed += 1
        meta["errors"].extend(delivery.errors)

    if failed == 0:
        status = "succeeded"
    elif failed < attempted:
        status = "partial"
    else:
        status = "failed"
    error = "; ".join(meta["errors"])
    return RunResult(
        status=status,
        fetched_count=fetched,
        inserted_count=inserted,
        deduped_count=fetched - inserted,
        error_message=(error or None) if status != "succeeded" else None,
        meta=meta,
    )
