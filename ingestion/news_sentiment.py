"""``score_news_sentiment``: rules-based sentiment v1 for news stories (ADR 0033).

Carried over from the prototype's ``analysis/sentiment.py`` (``RuleBasedSentimentEngine``, rules-v1):
the same weighted terms, scoring, thresholds and confidence. Changes:

* FinBERT and the engine registry stay in the prototype (CLAUDE.md, carry-over table).
* A story is scored once per rules ``VERSION``, from its first article's headline and summary, the
  text the importance step reads too. That text is parsed unchanged from the raw payloads (ADR 0030),
  so a new version recomputes every story; rows of older versions stay.

How it scores: each term found (whole words; phrases as written) adds its weight to the positive or
the negative side. The score is (positive - negative) / max(positive + negative, 1), so it lies
between -1 and 1; 0.15 or more is positive, -0.15 or less negative, anything between neutral.
Confidence grows with the weight found: 0.45 with no term, from 0.55 up to 0.95.

It is a rough, explainable signal for research and display, not a judgement: "record" and "cut" count
the same in any sentence. The run covers up to ``BATCH`` stories, history included, on the research
queue; it calls no provider.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from psycopg2.extensions import connection as Connection
from psycopg2.extras import execute_values

from orchestration.task_runs import RunResult, TaskRun

TASK_ID = "score_news_sentiment"
VERSION = "rules-v1"
BATCH = 5000

POSITIVE_TERMS = {
    "accelerate": 0.7,
    "beat": 0.8,
    "beats": 0.8,
    "breakthrough": 0.8,
    "contract": 0.5,
    "expand": 0.6,
    "growth": 0.6,
    "guidance raised": 0.9,
    "higher": 0.5,
    "launch": 0.4,
    "outperform": 0.8,
    "partnership": 0.5,
    "profit": 0.5,
    "record": 0.5,
    "revenue growth": 0.8,
    "surge": 0.8,
    "upgrade": 0.7,
    "wins": 0.6,
}
NEGATIVE_TERMS = {
    "antitrust": 0.6,
    "cut": 0.5,
    "cuts": 0.5,
    "decline": 0.7,
    "delay": 0.5,
    "downgrade": 0.7,
    "fall": 0.5,
    "falls": 0.5,
    "fraud": 0.9,
    "lawsuit": 0.7,
    "loss": 0.5,
    "miss": 0.8,
    "misses": 0.8,
    "probe": 0.6,
    "recall": 0.8,
    "risk": 0.4,
    "slump": 0.8,
    "warning": 0.8,
    "weak": 0.5,
}
THRESHOLD = 0.15


@dataclass(frozen=True)
class Sentiment:
    label: str
    score: float
    confidence: float
    positive_terms: tuple[str, ...]
    negative_terms: tuple[str, ...]


def _hits(text: str, terms: dict[str, float]) -> list[tuple[str, float]]:
    hits = []
    for term, weight in terms.items():
        found = term in text if " " in term else re.search(rf"\b{re.escape(term)}\b", text)
        if found:
            hits.append((term, weight))
    return hits


def score_text(headline: str, summary: str | None = None) -> Sentiment:
    """The rules' sentiment for a headline and summary."""
    text = re.sub(r"\s+", " ", f"{headline} {summary or ''}").strip().lower()
    positive = _hits(text, POSITIVE_TERMS)
    negative = _hits(text, NEGATIVE_TERMS)
    positive_weight = sum(weight for _, weight in positive)
    negative_weight = sum(weight for _, weight in negative)
    total = positive_weight + negative_weight
    if total == 0:
        score, confidence = 0.0, 0.45
    else:
        score = (positive_weight - negative_weight) / max(total, 1.0)
        confidence = 0.55 + 0.4 * min(1.0, total / 3.0)
    score = max(-1.0, min(1.0, round(score, 6)))
    label = "positive" if score >= THRESHOLD else "negative" if score <= -THRESHOLD else "neutral"
    return Sentiment(
        label=label,
        score=score,
        confidence=round(confidence, 6),
        positive_terms=tuple(term for term, _ in positive),
        negative_terms=tuple(term for term, _ in negative),
    )


def _batch(payload: dict[str, Any]) -> int:
    raw = payload.get("batch", BATCH)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 0
    if value <= 0:
        raise ValueError(f"batch must be a positive integer, got {raw!r}")
    return value


def score_news_sentiment(run: TaskRun, conn: Connection) -> RunResult:
    """Score up to ``batch`` stories without a row for the current version, newest first."""
    batch = _batch(run.payload)
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT s.id, first_item.headline, first_item.summary
            FROM news_stories s
            CROSS JOIN LATERAL (
                SELECT headline, summary FROM news_items WHERE story_id = s.id ORDER BY published_at, id LIMIT 1
            ) first_item
            WHERE NOT EXISTS (SELECT 1 FROM news_sentiment ns WHERE ns.story_id = s.id AND ns.version = %s)
            ORDER BY s.first_published_at DESC, s.id DESC
            LIMIT %s
            """,
            (VERSION, batch),
        )
        stories = cursor.fetchall()
        rows = []
        labels = {"positive": 0, "neutral": 0, "negative": 0}
        for story_id, headline, summary in stories:
            sentiment = score_text(headline, summary)
            labels[sentiment.label] += 1
            rows.append(
                (
                    story_id,
                    VERSION,
                    sentiment.label,
                    sentiment.score,
                    sentiment.confidence,
                    list(sentiment.positive_terms),
                    list(sentiment.negative_terms),
                    run.id,
                )
            )
        if rows:
            execute_values(
                cursor,
                """
                INSERT INTO news_sentiment (story_id, version, label, score, confidence, positive_terms, negative_terms,
                                            task_run_id)
                VALUES %s
                ON CONFLICT (story_id, version) DO NOTHING
                """,
                rows,
            )
            inserted = cursor.rowcount
        else:
            inserted = 0
        cursor.execute(
            """
            SELECT count(*) FROM news_stories s
            WHERE NOT EXISTS (SELECT 1 FROM news_sentiment ns WHERE ns.story_id = s.id AND ns.version = %s)
            """,
            (VERSION,),
        )
        remaining = int(cursor.fetchone()[0])
    conn.commit()
    return RunResult(
        status="succeeded",
        fetched_count=len(stories),
        inserted_count=inserted,
        deduped_count=len(stories) - inserted,
        meta={"version": VERSION, "labels": labels, "remaining": remaining},
    )
