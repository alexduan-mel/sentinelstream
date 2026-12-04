"""Read-only list of watchlist news for the Alerts page's News view (ADR 0032), with each story's
importance once it has been judged.

A page is the newest stories by ``known_at``, picked from the ``events`` index (ADR 0029) like the
filings list, one line per story however many watchlist companies it is linked to. Each line shows
the story's first article (headline, summary, link), the outlets that carried copies of it, and its
links with their confidence.

"About" narrows to links where the company leads the headline or is named as ``$TICKER`` (1.00);
the default "all" also shows stories that only mention it (0.70 in the headline, 0.40 in the summary).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel

from api.db import DbConn
from ingestion.events import NEWS_SOURCE

router = APIRouter(prefix="/api", tags=["news"])

ABOUT = 1.00


class NewsLink(BaseModel):
    ticker: str
    confidence: float
    method: Literal["headline_start", "cashtag", "headline", "summary"]


class NewsScore(BaseModel):
    """How important the story is for a company it is about (ADR 0032, step 2)."""

    ticker: str
    importance: Literal["high", "medium", "low"]
    event_type: str
    reason: str
    evidence: str | None
    scorer: Literal["claude", "rules"]
    # Why the rules judged it instead of Claude, when they did.
    fallback_reason: str | None


class NewsStory(BaseModel):
    id: int
    headline: str
    summary: str | None
    url: str | None
    outlets: list[str]
    item_count: int
    published_at: datetime
    first_seen_at: datetime
    # Loaded on the ticker's first poll (or a backfill), so never news to push.
    history: bool
    links: list[NewsLink]
    # The most important current score among the companies it is about. None until judged, and
    # always for history, which is never judged.
    score: NewsScore | None


class NewsPage(BaseModel):
    items: list[NewsStory]
    total: int


# The filtered stories, one row each, from the events index. The ticker filter and "about" apply to
# the same event, so "about NVDA" means NVDA leads that story, not some other company.
_ITEMS = f"""
    SELECT e.payload_ref::bigint AS story_id, max(e.known_at) AS known_at, min(e.id) AS first_id
    FROM events e
    WHERE e.source = '{NEWS_SOURCE}'
      AND (cardinality(%(tickers)s::text[]) = 0 OR e.ticker = ANY(%(tickers)s::text[]))
      AND (NOT %(about)s OR e.link_confidence >= {ABOUT})
      AND (%(seen_since)s::date IS NULL
           OR e.first_seen_at >= %(seen_since)s::date::timestamp AT TIME ZONE 'America/New_York')
      AND (NOT %(high)s OR EXISTS (
            SELECT 1 FROM news_current_scores sc
            WHERE sc.story_id = e.payload_ref::bigint AND sc.ticker = e.ticker AND sc.importance = 'high'))
    GROUP BY e.payload_ref
"""


@router.get("/news", response_model=NewsPage)
def list_news(
    conn: DbConn,
    ticker: Annotated[list[str] | None, Query()] = None,
    scope: Literal["about", "all"] = "about",
    importance: Literal["high"] | None = None,
    seen_since: date | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> NewsPage:
    """Stories newest first, filtered by watchlist ticker, by how surely they are about it, by
    importance (``high``: judged High for a filtered company), and by the New York day they were first
    seen from. ``importance=high`` never shows history, which is never judged."""
    params: dict[str, Any] = {
        "tickers": [symbol.strip().upper() for symbol in ticker or [] if symbol.strip()],
        "about": scope == "about",
        "high": importance == "high",
        "seen_since": seen_since,
        "limit": limit,
        "offset": offset,
    }
    with conn.cursor() as cursor:
        cursor.execute(f"SELECT COUNT(*) FROM ({_ITEMS}) items", params)
        total = int(cursor.fetchone()[0])
        cursor.execute(
            f"""
            WITH page AS MATERIALIZED (
                {_ITEMS}
                ORDER BY known_at DESC, first_id DESC
                LIMIT %(limit)s OFFSET %(offset)s)
            SELECT s.id, first_item.headline, first_item.summary, first_item.url, outlets.names, s.item_count,
                   s.first_published_at, s.first_seen_at, s.is_backfill, links.rows, score.row
            FROM page p
            JOIN news_stories s ON s.id = p.story_id
            CROSS JOIN LATERAL (
                SELECT i.headline, i.summary, i.url FROM news_items i
                WHERE i.story_id = s.id ORDER BY i.published_at, i.id LIMIT 1
            ) first_item
            CROSS JOIN LATERAL (
                SELECT COALESCE(array_agg(DISTINCT i.outlet) FILTER (WHERE i.outlet IS NOT NULL),
                                ARRAY[]::text[]) AS names
                FROM news_items i WHERE i.story_id = s.id
            ) outlets
            CROSS JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_array(l.ticker, l.link_confidence, l.method)
                                 ORDER BY l.link_confidence DESC, l.ticker) AS rows
                FROM news_links l WHERE l.story_id = s.id
            ) links
            LEFT JOIN LATERAL (
                SELECT jsonb_build_array(sc.ticker, sc.importance, sc.event_type, sc.reason, sc.evidence,
                                         sc.scorer, sc.fallback_reason) AS row
                FROM news_current_scores sc WHERE sc.story_id = s.id
                ORDER BY CASE sc.importance WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, sc.scored_at DESC
                LIMIT 1
            ) score ON TRUE
            ORDER BY p.known_at DESC, p.first_id DESC
            """,
            params,
        )
        rows = cursor.fetchall()
    return NewsPage(items=[_story(row) for row in rows], total=total)


def _story(row: tuple[Any, ...]) -> NewsStory:
    return NewsStory(
        id=row[0],
        headline=row[1],
        summary=row[2],
        url=row[3],
        outlets=sorted(row[4]),
        item_count=row[5],
        published_at=row[6],
        first_seen_at=row[7],
        history=row[8],
        links=[NewsLink(ticker=t, confidence=float(c), method=m) for t, c, m in row[9] or []],
        score=None if row[10] is None else NewsScore(**dict(zip(_SCORE_FIELDS, row[10], strict=True))),
    )


_SCORE_FIELDS = ("ticker", "importance", "event_type", "reason", "evidence", "scorer", "fallback_reason")
