"""Rules-based sentiment v1 for news stories (ADR 0033), carried over from the prototype."""

from __future__ import annotations

import pytest

from ingestion import news_sentiment
from ingestion.news import ingest_news
from ingestion.news_sentiment import VERSION, score_news_sentiment, score_text
from orchestration.task_runs import TaskRun, enqueue_run
from tests.test_news import NBIS_NEWS, NOW, FakeFinnhub, _rows, _watch
from tests.test_news import _run as news_run


def test_no_term_is_neutral_with_low_confidence() -> None:
    sentiment = score_text("Nebius to participate in upcoming investor conferences")
    assert (sentiment.label, sentiment.score, sentiment.confidence) == ("neutral", 0.0, 0.45)
    assert sentiment.positive_terms == sentiment.negative_terms == ()


def test_terms_are_weighed_as_in_the_prototype() -> None:
    # beats 0.8 + record 0.5 = 1.3 positive: score 1.3 / 1.3 = 1, confidence 0.55 + 0.4 * 1.3 / 3.
    up = score_text("Nvidia beats estimates on record data center revenue")
    assert (up.label, up.score, up.confidence) == ("positive", 1.0, round(0.55 + 0.4 * 1.3 / 3, 6))
    assert up.positive_terms == ("beats", "record")
    # lawsuit 0.7 against growth 0.6: (0.6 - 0.7) / 1.3 is under 0.15 either way, so neutral.
    mixed = score_text("Amazon growth slows as lawsuit looms")
    assert mixed.label == "neutral" and mixed.score == round(-0.1 / 1.3, 6)
    down = score_text("Amazon faces antitrust probe", "Regulators open a probe into its marketplace")
    assert (down.label, down.score) == ("negative", -1.0)
    assert down.negative_terms == ("antitrust", "probe")


def test_whole_words_only_and_phrases_as_written() -> None:
    assert score_text("Recalled executives; a weakness").negative_terms == ()  # not "recall", "weak"
    assert score_text("Alphabet guidance raised for 2027").positive_terms == ("guidance raised",)
    assert score_text("GUIDANCE  RAISED").positive_terms == ("guidance raised",)  # case and spacing


def _run(conn, **payload) -> TaskRun:
    run_id = enqueue_run(conn, "score_news_sentiment", trigger_source="test", run_mode="scheduled", requested_by="t")
    conn.commit()
    return TaskRun(run_id, "score_news_sentiment", "t", "test", "scheduled", "t", [], None, False, payload)


def test_every_story_is_scored_once_per_version_history_included(connect_app_db, monkeypatch) -> None:
    conn = connect_app_db()
    _watch(conn, "NBIS")
    ingest_news(news_run(conn), conn, finnhub=FakeFinnhub({"NBIS": NBIS_NEWS}).client(), now=NOW)  # all history

    first = score_news_sentiment(_run(conn, batch=2), conn)
    rest = score_news_sentiment(_run(conn), conn)
    again = score_news_sentiment(_run(conn), conn)

    assert (first.inserted_count, first.meta["remaining"]) == (2, 1)
    assert (rest.inserted_count, rest.meta["remaining"]) == (1, 0)
    assert again.fetched_count == 0
    scored = _rows(
        conn,
        "SELECT s.headline, ns.label, ns.positive_terms FROM news_sentiment ns "
        "JOIN news_stories s ON s.id = ns.story_id WHERE ns.version = %s ORDER BY s.first_published_at",
        (VERSION,),
    )
    assert [row[0] for row in scored] == [
        NBIS_NEWS[0]["headline"],
        NBIS_NEWS[2]["headline"],
        NBIS_NEWS[3]["headline"],
    ]  # the release's two copies are one story
    # "Nebius expands …" is neutral: v1 matches whole words, so "expands" is not "expand".
    assert scored[0][1:] == ("neutral", [])
    # A new rules version scores every story again, and keeps the old rows.
    monkeypatch.setattr(news_sentiment, "VERSION", "rules-v2")
    recomputed = score_news_sentiment(_run(conn), conn)
    assert recomputed.inserted_count == 3
    assert _rows(conn, "SELECT version, count(*) FROM news_sentiment GROUP BY 1 ORDER BY 1") == [
        ("rules-v1", 3),
        ("rules-v2", 3),
    ]


def test_batch_must_be_positive(connect_app_db) -> None:
    conn = connect_app_db()
    with pytest.raises(ValueError, match="batch"):
        score_news_sentiment(_run(conn, batch=0), conn)
