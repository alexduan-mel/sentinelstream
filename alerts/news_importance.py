"""How important each live news story is, for the company it is about (ADR 0032, step 2).

``ingest_news`` calls :func:`score_news` after storing a poll's articles, with what is left of its time
budget. A story is due once for each company it is **about** (link confidence 1.00), unless it is
backfill or older than ``SCORE_WITHIN``. Each is judged by Claude Haiku at effort ``low`` with a
structured answer (``Judgement``), then checked here (ground rule 6):

- ``evidence`` must appear word for word in the story's headline or summary (cite or reject);
- ``reason`` must be one short sentence with no advice about the stock (ground rule 7).

When Claude can't judge (no ``ANTHROPIC_API_KEY``, an error or timeout, a refusal, an answer that
fails the checks, or ``NEWS_SCORING_DAILY_LIMIT`` calls already made today in New York), the story is
judged by keyword rules (:func:`rules_judgement`) and the row says why. Rules judgements are shown but
never pushed to Slack.

Prompt v2 (4 Dec 2026, after the first two days of alerts): Claude also sees the company's important
news of the last 3 days and says whether the story is a **follow-up** of one of them (more coverage
of the same development); follow-ups are not pushed. High is kept for things that happened or were
confirmed, not reports of plans or explainers, and a company joining a widely covered industry or
government initiative counts (``industry_initiative``). Every row names its scorer and
version, so a new prompt or rule set can score stored stories again from their kept text.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from psycopg2.extensions import connection as Connection
from pydantic import BaseModel, Field

from filings.change_summaries import TRADING_ADVICE
from ingestion.market_calendar import NEW_YORK

LOGGER = logging.getLogger(__name__)

MODEL = "claude-haiku-5-5"
# Raise when the prompt or the checks change, so recent stories are judged again.
PROMPT_VERSION = 2
RULES_VERSION = 1
DEFAULT_DAILY_LIMIT = 500
CALL_TIMEOUT = 15.0  # seconds
SCORE_WITHIN = timedelta(days=2)  # a story first seen earlier than this is not judged
MAX_REASON_CHARS = 200
MAX_EVIDENCE_WORDS = 30
FOLLOW_UP_WINDOW = timedelta(days=3)  # earlier important news shown to Claude
EARLIER_STORIES = 8

EventType = Literal[
    "results",
    "guidance",
    "acquisition_or_merger",
    "leadership_change",
    "debt_or_share_offering",
    "buyback_or_dividend",
    "major_contract_or_partnership",
    "product_launch",
    "legal_or_regulatory",
    "layoffs_or_restructuring",
    "industry_initiative",
    "analyst_rating",
    "market_commentary",
    "other",
]
Importance = Literal["high", "medium", "low"]

# The kinds of event in plain words, for Slack and the digest (the web app has its own copy).
EVENT_LABELS = {
    "results": "Results",
    "guidance": "Guidance",
    "acquisition_or_merger": "Acquisition or merger",
    "leadership_change": "Leadership change",
    "debt_or_share_offering": "Debt or share offering",
    "buyback_or_dividend": "Buyback or dividend",
    "major_contract_or_partnership": "Major contract or partnership",
    "product_launch": "Product launch",
    "legal_or_regulatory": "Legal or regulatory",
    "layoffs_or_restructuring": "Layoffs or restructuring",
    "industry_initiative": "Industry or government initiative",
    "analyst_rating": "Analyst rating",
    "market_commentary": "Market commentary",
    "other": "Other",
}


class Judgement(BaseModel):
    """What Claude returns for one story."""

    about_company: bool = Field(
        description="True if the story is mainly about this company, or this company is one of a few named "
        "participants in a joint action."
    )
    event_type: EventType
    importance: Importance
    follow_up: bool = Field(
        description="True if the story covers the same development as one of the earlier important stories listed."
    )
    reason: str = Field(description="At most 15 words adding what the headline leaves out; never repeat it.")
    evidence: str = Field(description="An exact quote, copied word for word from the headline or summary.")


SYSTEM = """You judge how important a news story is for one company, for a long-term investor who \
reads a few alerts a day and is new to finance.

You receive the company, the story's headline, summary and outlets, and the company's important news \
of the last 3 days. Answer:
- about_company: true if the story is mainly about this company, or this company is one of a few \
named participants in a joint action (for example, several companies backing a government call). \
False if it just mentions the company.
- event_type: the kind of event.
- importance:
  - high: a development a long-term holder would want to know the same day, that has happened or that \
the company or an official body confirmed: results or a change to guidance; an acquisition or merger; \
a change of CEO, CFO or chair; a debt or share offering or other large financing; a new or changed \
buyback or dividend; a major contract or partnership; legal or regulatory action with real \
consequences; large layoffs or a restructuring; a launch that defines the company's business; the \
company publicly joining or leading a widely covered industry or government initiative.
  - medium: other company-specific news, such as ordinary product launches or smaller partnerships; \
and reports that the company is considering, weighing or in talks about something, rumours, previews \
and explainers, even about a high kind of event. Judge the event, not the share-price move: "X jumps \
on a Y deal" is about the deal.
  - low: analyst ratings and price targets, stock price moves, opinion and "stocks to buy" pieces, \
market round-ups, and stories mainly about other companies. These are never high.
- follow_up: true if the story covers the same development as one of the earlier important stories \
listed: more coverage, reactions, details or analysis of it. False if it reports a new development, \
such as a new decision, announcement, filing or official action, or if no earlier story is listed.
- reason: at most 15 plain words adding what the headline leaves out; never repeat the headline. \
Describe; never say whether to buy, sell or hold, and never call the stock cheap, expensive, good or bad.
- evidence: copy, word for word, the shortest part of the headline (or, if the headline doesn't show \
the event, the summary) that shows the event, at most 15 words. Copy it exactly, with the same \
punctuation; do not paraphrase or join separate parts."""


# --- checks and rules ------------------------------------------------------------------------------

_SPACES = re.compile(r"\s+")
_QUOTES = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"'})


def _normalise(text: str) -> str:
    return _SPACES.sub(" ", text.translate(_QUOTES)).strip()


def quote_in(quote: str, text: str) -> bool:
    """Whether ``quote`` appears in ``text``, ignoring case, spacing and curly quotes."""
    return _normalise(quote).lower() in _normalise(text).lower()


def check_judgement(judgement: Judgement, text: str) -> str | None:
    """Why the answer can't be kept, or None. ``text`` is the headline and summary Claude read."""
    evidence = _normalise(judgement.evidence)
    if not evidence:
        return "no evidence quoted"
    if len(evidence.split()) > MAX_EVIDENCE_WORDS:
        return "the evidence quote is too long"
    if not quote_in(evidence, text):
        return "the evidence quote is not in the story"
    reason = judgement.reason.strip()
    if not reason or len(reason) > MAX_REASON_CHARS:
        return "the reason is empty or too long"
    if TRADING_ADVICE.search(reason):
        return "the reason gives advice about the stock"
    return None


# Rules v1 (ADR 0032): an event word in the headline of a story about the company makes it high, as
# does wide coverage; analyst and price stories are low. The first pattern that matches wins.
_RULES: list[tuple[str, Importance, re.Pattern[str]]] = [
    ("analyst_rating", "low", re.compile(r"\b(upgrades?|downgrades?|price target|initiates coverage|rating)\b", re.I)),
    ("acquisition_or_merger", "high", re.compile(r"\b(acquires?|acquisition|merger|merge|takeover)\b", re.I)),
    ("leadership_change", "high", re.compile(r"\b(resigns?|steps? down|appoints?|names new|new ceo|new cfo)\b", re.I)),
    ("debt_or_share_offering", "high", re.compile(r"\b(offering|convertible|notes due|share sale)\b", re.I)),
    ("buyback_or_dividend", "high", re.compile(r"\b(buyback|repurchase|dividend)\b", re.I)),
    ("guidance", "high", re.compile(r"\b(guidance|outlook|forecast)\b", re.I)),
    ("legal_or_regulatory", "high", re.compile(r"\b(investigation|lawsuit|sues|sued|probe|antitrust|recall)\b", re.I)),
    ("layoffs_or_restructuring", "high", re.compile(r"\b(layoffs?|job cuts|restructur\w*)\b", re.I)),
    ("major_contract_or_partnership", "high", re.compile(r"\bcontracts?\b", re.I)),
    ("results", "medium", re.compile(r"\b(results|earnings|revenue)\b", re.I)),
    ("product_launch", "medium", re.compile(r"\b(launch\w*|unveils?|introduces?)\b", re.I)),
]
WIDE_COVERAGE = 3


def rules_judgement(headline: str, outlet_count: int) -> Judgement:
    """The keyword rules' judgement of a story about the company: its kind, importance and the words."""
    for event_type, importance, pattern in _RULES:
        match = pattern.search(headline)
        if match:
            return Judgement(
                about_company=True,
                event_type=event_type,
                importance=importance,
                follow_up=False,
                reason=f"The headline says {match.group(0).lower()!r}.",
                evidence=match.group(0),
            )
    if outlet_count >= WIDE_COVERAGE:
        return Judgement(
            about_company=True,
            event_type="other",
            importance="high",
            follow_up=False,
            reason=f"{outlet_count} outlets carried the story.",
            evidence=headline,
        )
    return Judgement(
        about_company=True,
        event_type="other",
        importance="low",
        follow_up=False,
        reason="No event word in the headline.",
        evidence="",
    )


# --- calling Claude --------------------------------------------------------------------------------


class ScoringConfigurationError(RuntimeError):
    pass


class RetryLater(RuntimeError):
    """A failure before Claude did any work (network, rate limit, overload, a spend limit)."""


@dataclass
class Answer:
    judgement: Judgement | None  # None when Claude declined
    model: str
    request_id: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0


Scorer = Callable[[str], Answer]


def claude_scorer(client: Any = None) -> Scorer:
    """Asks Claude Haiku for a schema-validated judgement. ``client`` is for tests."""
    if client is None and not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        raise ScoringConfigurationError("ANTHROPIC_API_KEY is not set, so news is judged by rules")
    import anthropic  # imported here so the rest of the app never needs the SDK

    # No SDK retries: a story that can't be judged in time is judged by rules instead.
    client = client or anthropic.Anthropic(max_retries=0, timeout=CALL_TIMEOUT)

    def score(prompt: str) -> Answer:
        try:
            response = client.messages.parse(
                model=MODEL,
                max_tokens=2048,
                system=SYSTEM,
                messages=[{"role": "user", "content": prompt}],
                output_config={"effort": "low"},
                output_format=Judgement,
            )
        except (anthropic.APIConnectionError, anthropic.RateLimitError, anthropic.InternalServerError) as exc:
            raise RetryLater(str(exc)) from exc
        if response.stop_reason == "refusal":
            judgement = None
        elif response.stop_reason == "max_tokens" or response.parsed_output is None:
            raise ValueError(f"no usable answer (stop_reason {response.stop_reason})")
        else:
            judgement = response.parsed_output
        return Answer(
            judgement=judgement,
            model=response.model,
            request_id=getattr(response, "_request_id", None),
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
        )

    return score


def daily_limit_from_env() -> int:
    raw = os.environ.get("NEWS_SCORING_DAILY_LIMIT", "").strip()
    if not raw:
        return DEFAULT_DAILY_LIMIT
    try:
        value = int(raw)
    except ValueError:
        value = -1
    if value < 0:
        raise ScoringConfigurationError(f"NEWS_SCORING_DAILY_LIMIT must be 0 or more, got {raw!r}")
    return value


# --- which stories, and storing scores -------------------------------------------------------------


@dataclass(frozen=True)
class DueStory:
    story_id: int
    ticker: str
    company: str
    headline: str
    summary: str | None
    outlets: tuple[str, ...]
    published_at: datetime
    # The company's important news of the last FOLLOW_UP_WINDOW published before this story, newest first.
    earlier: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        return f"{self.headline}\n{self.summary or ''}".strip()

    def prompt(self) -> str:
        outlets = ", ".join(self.outlets) or "unknown"
        return (
            f"Company: {self.company} ({self.ticker})\n"
            f"Published: {self.published_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC\n"
            f"Outlets: {outlets}\n"
            f"Headline: {self.headline}\n"
            f"Summary: {self.summary or '(none)'}\n\n"
            f"Earlier important news about {self.company} (last 3 days):\n"
            + ("\n".join(f"- {line}" for line in self.earlier) if self.earlier else "(none)")
        )


def due_stories(conn: Connection, now: datetime, limit: int) -> list[DueStory]:
    """Live stories about a company with no score from the current prompt or rules: never-judged first,
    then oldest first."""
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT s.id, l.ticker, COALESCE(i.news_names[1], i.name, l.ticker), first_item.headline,
                   first_item.summary, outlets.names, s.first_published_at
            FROM news_links l
            JOIN news_stories s ON s.id = l.story_id
            JOIN instruments i ON i.symbol = l.ticker
            CROSS JOIN LATERAL (
                SELECT headline, summary FROM news_items
                WHERE story_id = s.id ORDER BY published_at, id LIMIT 1
            ) first_item
            CROSS JOIN LATERAL (
                SELECT COALESCE(array_agg(DISTINCT outlet ORDER BY outlet) FILTER (WHERE outlet IS NOT NULL),
                                ARRAY[]::text[]) AS names
                FROM news_items WHERE story_id = s.id
            ) outlets
            WHERE l.link_confidence >= 1.00 AND NOT s.is_backfill AND s.first_seen_at >= %(since)s
              AND NOT EXISTS (
                SELECT 1 FROM news_scores sc
                WHERE sc.story_id = s.id AND sc.ticker = l.ticker
                  AND ((sc.scorer = 'claude' AND sc.version = %(prompt)s)
                       OR (sc.scorer = 'rules' AND sc.version = %(rules)s)))
            -- New stories before ones judged by an older prompt; oldest first, so an earlier story is
            -- judged before its follow-ups.
            ORDER BY EXISTS (SELECT 1 FROM news_scores o WHERE o.story_id = s.id AND o.ticker = l.ticker),
                     s.first_published_at, s.id
            LIMIT %(limit)s
            """,
            {"since": now - SCORE_WITHIN, "prompt": PROMPT_VERSION, "rules": RULES_VERSION, "limit": limit},
        )
        rows = cursor.fetchall()
    conn.commit()
    return [DueStory(r[0], r[1], r[2], r[3], r[4], tuple(r[5]), r[6]) for r in rows]


def earlier_news(conn: Connection, story: DueStory) -> tuple[str, ...]:
    """The company's important news published in the ``FOLLOW_UP_WINDOW`` before ``story``, newest first:
    stories judged high for it (and not follow-ups) or sent to Slack. Read just before each call, so a
    story judged earlier in the same run counts."""
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT to_char(e.first_published_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI') || ' UTC: ' || e.headline
            FROM news_stories e
            WHERE e.id <> %(story)s AND NOT e.is_backfill
              AND e.first_published_at <= %(published)s AND e.first_published_at >= %(published)s - %(window)s
              AND (EXISTS (SELECT 1 FROM news_current_scores c
                           WHERE c.story_id = e.id AND c.ticker = %(ticker)s AND c.importance = 'high'
                             AND c.about_company AND NOT COALESCE(c.follow_up, false))
                   OR EXISTS (SELECT 1 FROM news_deliveries d
                              WHERE d.story_id = e.id AND d.ticker = %(ticker)s AND d.status = 'delivered'))
            ORDER BY e.first_published_at DESC, e.id DESC
            LIMIT %(limit)s
            """,
            {
                "story": story.story_id,
                "ticker": story.ticker,
                "published": story.published_at,
                "window": FOLLOW_UP_WINDOW,
                "limit": EARLIER_STORIES,
            },
        )
        rows = cursor.fetchall()
    conn.commit()
    return tuple(row[0] for row in rows)


def claude_calls_today(conn: Connection, now: datetime) -> int:
    """Claude calls made since midnight in New York, kept or not."""
    midnight = now.astimezone(NEW_YORK).replace(hour=0, minute=0, second=0, microsecond=0)
    with conn.cursor() as cursor:
        cursor.execute("SELECT count(*) FROM news_scores WHERE claude_called AND scored_at >= %s", (midnight,))
        count = int(cursor.fetchone()[0])
    conn.commit()
    return count


def _store(
    conn: Connection,
    story: DueStory,
    judgement: Judgement,
    *,
    scorer: str,
    fallback_reason: str | None = None,
    answer: Answer | None = None,
    claude_called: bool = False,
    task_run_id: int | None,
) -> None:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO news_scores (story_id, ticker, scorer, version, about_company, event_type, importance,
                                     follow_up, reason, evidence, fallback_reason, claude_called, model,
                                     request_id, input_tokens, output_tokens, task_run_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (story_id, ticker, scorer, version) DO NOTHING
            """,
            (
                story.story_id,
                story.ticker,
                scorer,
                PROMPT_VERSION if scorer == "claude" else RULES_VERSION,
                judgement.about_company,
                judgement.event_type,
                judgement.importance,
                judgement.follow_up if scorer == "claude" else None,
                judgement.reason.strip(),
                judgement.evidence.strip() or None,
                fallback_reason,
                claude_called,
                answer.model if answer else None,
                answer.request_id if answer else None,
                answer.input_tokens if answer else None,
                answer.output_tokens if answer else None,
                task_run_id,
            ),
        )
    conn.commit()


@dataclass
class ScoringStats:
    claude: int = 0
    rules: int = 0
    deferred: int = 0
    fallbacks: dict[str, int] = field(default_factory=dict)
    config_error: str | None = None

    def as_meta(self) -> dict[str, Any]:
        meta: dict[str, Any] = {"claude": self.claude, "rules": self.rules}
        if self.deferred:
            meta["deferred"] = self.deferred
        if self.fallbacks:
            meta["fallbacks"] = self.fallbacks
        return meta


def score_news(
    conn: Connection,
    *,
    now: datetime,
    time_left: Callable[[], float],
    make_scorer: Callable[[], Scorer] = claude_scorer,
    daily_limit: int | None = None,
    task_run_id: int | None = None,
    max_stories: int = 50,
) -> ScoringStats:
    """Judge the due stories while there is time for one more Claude call; the rest wait."""
    stats = ScoringStats()
    due = due_stories(conn, now, max_stories)
    if not due:
        return stats
    scorer: Scorer | None = None
    unavailable: str | None = None
    try:
        limit = daily_limit if daily_limit is not None else daily_limit_from_env()
    except ScoringConfigurationError as exc:
        limit, unavailable = 0, str(exc)
        stats.config_error = unavailable
    called = claude_calls_today(conn, now)
    if not unavailable and limit > called:
        try:
            scorer = make_scorer()
        except ScoringConfigurationError as exc:
            unavailable = str(exc)
            stats.config_error = unavailable

    def fallback(story: DueStory, why: str, *, answer: Answer | None = None, called_claude: bool = False) -> None:
        judgement = rules_judgement(story.headline, len(story.outlets))
        _store(
            conn,
            story,
            judgement,
            scorer="rules",
            fallback_reason=why,
            answer=answer,
            claude_called=called_claude,
            task_run_id=task_run_id,
        )
        stats.rules += 1
        key = why.split(":")[0]
        stats.fallbacks[key] = stats.fallbacks.get(key, 0) + 1

    for position, story in enumerate(due):
        if time_left() < CALL_TIMEOUT:
            stats.deferred = len(due) - position
            break
        if unavailable:
            fallback(story, unavailable)
            continue
        if scorer is None or called >= limit:
            fallback(story, f"daily limit: {limit} Claude scorings a day reached")
            continue
        called += 1
        story = replace(story, earlier=earlier_news(conn, story))
        try:
            answer = scorer(story.prompt())
        except Exception as exc:  # noqa: BLE001 - any failure falls back to the rules, and says why
            LOGGER.warning("news_scoring_failed story=%d error=%s", story.story_id, exc)
            fallback(story, f"Claude failed: {type(exc).__name__}: {exc}"[:300], called_claude=True)
            continue
        if answer.judgement is None:
            fallback(story, "Claude declined to judge it", answer=answer, called_claude=True)
            continue
        problem = check_judgement(answer.judgement, story.text)
        if problem:
            fallback(story, f"Claude's answer was rejected: {problem}", answer=answer, called_claude=True)
            continue
        _store(
            conn, story, answer.judgement, scorer="claude", answer=answer, claude_called=True, task_run_id=task_run_id
        )
        stats.claude += 1
    return stats
