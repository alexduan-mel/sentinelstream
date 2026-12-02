"""How important each live news story is (ADR 0032, step 2): Claude Haiku, checked, with rules as the fallback."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from alerts.news_importance import (
    MODEL,
    Answer,
    Judgement,
    RetryLater,
    ScoringConfigurationError,
    check_judgement,
    claude_scorer,
    daily_limit_from_env,
    due_stories,
    rules_judgement,
)
from ingestion.news import ingest_news
from tests.test_news import NBIS_NEWS, NOW, FakeFinnhub, _rows, _run, _watch

JUMPS = NBIS_NEWS[2]["headline"]  # "Nebius Jumps 8% on Multiyear GPU Deal and Expanded Partner Network"


def _judgement(**overrides) -> Judgement:
    values = {
        "about_company": True,
        "event_type": "major_contract_or_partnership",
        "importance": "high",
        "reason": "Nebius signed a multiyear GPU deal and widened its partner network.",
        "evidence": "Multiyear GPU Deal",
    }
    return Judgement(**{**values, **overrides})


# --- checks and rules ------------------------------------------------------------------------------


def test_a_judgement_is_kept_only_with_a_real_quote_and_no_advice() -> None:
    text = "Nebius’s “Token Factory” Jumps on Multiyear GPU Deal\nAMSTERDAM -- Nebius today announced"
    assert check_judgement(_judgement(), text) is None
    # Curly quotes and spacing don't matter; the words do.
    assert check_judgement(_judgement(evidence='Nebius\'s "Token Factory"'), text) is None
    assert check_judgement(_judgement(evidence="multiyear  gpu deal"), text) is None
    assert check_judgement(_judgement(evidence="a record quarter"), text) == "the evidence quote is not in the story"
    assert check_judgement(_judgement(evidence=""), text) == "no evidence quoted"
    assert check_judgement(_judgement(reason="Investors should buy the stock now."), text) == (
        "the reason gives advice about the stock"
    )
    assert check_judgement(_judgement(reason="x" * 201), text) == "the reason is empty or too long"


@pytest.mark.parametrize(
    ("headline", "outlets", "event_type", "importance"),
    [
        (
            "Amazon.com, Inc. Announces Proposed Offering of $13 Billion Convertible Senior Notes",
            1,
            "debt_or_share_offering",
            "high",
        ),
        ("Nvidia names new CFO as Kress becomes interim chief", 1, "leadership_change", "high"),
        ("Baird upgrades Nvidia, raises price target", 1, "analyst_rating", "low"),
        ("SpaceX wins $2 billion Space Force contract", 1, "major_contract_or_partnership", "high"),
        ("Amazon unveils new Alexa devices", 1, "product_launch", "medium"),
        ("Nebius expands enterprise access to its AI Cloud through global partner ecosystem", 1, "other", "low"),
        ("Nebius expands enterprise access to its AI Cloud through global partner ecosystem", 3, "other", "high"),
    ],
)
def test_rules_read_the_headline(headline, outlets, event_type, importance) -> None:
    judgement = rules_judgement(headline, outlets)
    assert (judgement.event_type, judgement.importance) == (event_type, importance)
    assert judgement.evidence in headline


# --- the Claude call ---------------------------------------------------------------------------------


class FakeMessages:
    def __init__(self, response=None, error: Exception | None = None) -> None:
        self.response, self.error, self.calls = response, error, []

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


def _response(stop_reason: str = "end_turn", parsed: Judgement | None = None):
    return SimpleNamespace(
        stop_reason=stop_reason,
        parsed_output=parsed,
        model=MODEL,
        usage=SimpleNamespace(input_tokens=900, output_tokens=120),
        _request_id="req_1",
    )


def test_claude_is_asked_for_a_structured_answer_at_low_effort() -> None:
    messages = FakeMessages(_response(parsed=_judgement()))
    answer = claude_scorer(SimpleNamespace(messages=messages))("Company: Nebius (NBIS)")

    assert answer.judgement == _judgement()
    assert (answer.model, answer.request_id, answer.input_tokens, answer.output_tokens) == (MODEL, "req_1", 900, 120)
    [call] = messages.calls
    assert call["model"] == "claude-haiku-5-5"
    assert call["output_config"] == {"effort": "low"}
    assert call["output_format"] is Judgement


def test_claude_declines_cuts_off_and_network_errors() -> None:
    declined = claude_scorer(SimpleNamespace(messages=FakeMessages(_response("refusal"))))("p")
    assert declined.judgement is None
    with pytest.raises(ValueError, match="max_tokens"):
        claude_scorer(SimpleNamespace(messages=FakeMessages(_response("max_tokens"))))("p")

    import anthropic

    error = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
    with pytest.raises(RetryLater):
        claude_scorer(SimpleNamespace(messages=FakeMessages(error=error)))("p")


def test_settings_fail_clearly(monkeypatch) -> None:
    with pytest.raises(ScoringConfigurationError, match="ANTHROPIC_API_KEY is not set"):
        claude_scorer()
    monkeypatch.setenv("NEWS_SCORING_DAILY_LIMIT", "lots")
    with pytest.raises(ScoringConfigurationError, match="0 or more"):
        daily_limit_from_env()
    monkeypatch.setenv("NEWS_SCORING_DAILY_LIMIT", "0")
    assert daily_limit_from_env() == 0
    monkeypatch.delenv("NEWS_SCORING_DAILY_LIMIT")
    assert daily_limit_from_env() == 500


# --- scoring stored stories (against Postgres) ---------------------------------------------------------


class RecordingScorer:
    def __init__(self, answer: Answer | Exception | None = None) -> None:
        self.answer = answer or Answer(judgement=_judgement(), model=MODEL, input_tokens=900, output_tokens=120)
        self.prompts: list[str] = []

    def __call__(self, prompt: str) -> Answer:
        self.prompts.append(prompt)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _live_news(conn, scorer=None, **kwargs):
    """The first poll stores 101-102 as history; the second adds 103 (about NBIS) and 104 (no link)."""
    _watch(conn, "NBIS")
    fake = FakeFinnhub({"NBIS": NBIS_NEWS[:2]})
    ingest_news(_run(conn), conn, finnhub=fake.client(), now=NOW, make_scorer=lambda: RecordingScorer())
    fake.news["NBIS"] = NBIS_NEWS
    return ingest_news(
        _run(conn), conn, finnhub=fake.client(), now=NOW, make_scorer=lambda: scorer or RecordingScorer(), **kwargs
    )


def _scores(conn) -> list[tuple]:
    return _rows(
        conn,
        "SELECT st.headline, sc.ticker, sc.scorer, sc.importance, sc.fallback_reason, sc.claude_called "
        "FROM news_scores sc JOIN news_stories st ON st.id = sc.story_id ORDER BY sc.id",
    )


def test_only_live_stories_about_a_company_are_judged_once(connect_app_db) -> None:
    conn = connect_app_db()
    scorer = RecordingScorer()

    result = _live_news(conn, scorer)

    assert result.status == "succeeded"
    assert result.meta["scoring"] == {"claude": 1, "rules": 0}
    # 101-102 are history and 104 names no company: only 103 is judged.
    assert _scores(conn) == [(JUMPS, "NBIS", "claude", "high", None, True)]
    [prompt] = scorer.prompts
    assert "Company: Nebius (NBIS)" in prompt and f"Headline: {JUMPS}" in prompt
    tokens = _rows(conn, "SELECT model, input_tokens, output_tokens, evidence FROM news_scores")
    assert tokens == [(MODEL, 900, 120, "Multiyear GPU Deal")]

    again = ingest_news(
        _run(conn), conn, finnhub=FakeFinnhub({"NBIS": NBIS_NEWS}).client(), now=NOW, make_scorer=lambda: scorer
    )
    assert again.meta["scoring"] == {"claude": 0, "rules": 0}
    assert len(scorer.prompts) == 1


def test_an_answer_without_a_real_quote_falls_back_to_the_rules(connect_app_db) -> None:
    conn = connect_app_db()
    made_up = Answer(judgement=_judgement(evidence="record revenue of $9 billion"), model=MODEL)

    _live_news(conn, RecordingScorer(made_up))

    [(headline, _, scorer, importance, why, called)] = _scores(conn)
    assert (scorer, called) == ("rules", True)
    assert why == "Claude's answer was rejected: the evidence quote is not in the story"
    assert importance == "low"  # no event word in "Nebius Jumps 8% on Multiyear GPU Deal ..."


def test_a_failed_call_falls_back_to_the_rules(connect_app_db) -> None:
    conn = connect_app_db()
    result = _live_news(conn, RecordingScorer(TimeoutError("read timed out")))

    [(_, _, scorer, _, why, called)] = _scores(conn)
    assert (scorer, called) == ("rules", True)
    assert why.startswith("Claude failed: TimeoutError")
    assert result.status == "succeeded"


def test_the_daily_limit_falls_back_to_the_rules(connect_app_db) -> None:
    conn = connect_app_db()
    _live_news(conn, daily_limit=0)
    [(_, _, scorer, _, why, called)] = _scores(conn)
    assert (scorer, why, called) == ("rules", "daily limit: 0 Claude scorings a day reached", False)


def test_a_missing_key_is_reported_but_news_still_flows(connect_app_db) -> None:
    conn = connect_app_db()

    def no_key():
        raise ScoringConfigurationError("ANTHROPIC_API_KEY is not set, so news is judged by rules")

    _watch(conn, "NBIS")
    fake = FakeFinnhub({"NBIS": NBIS_NEWS[:2]})
    ingest_news(_run(conn), conn, finnhub=fake.client(), now=NOW, make_scorer=no_key)
    fake.news["NBIS"] = NBIS_NEWS
    result = ingest_news(_run(conn), conn, finnhub=fake.client(), now=NOW, make_scorer=no_key)

    assert result.status == "partial" and "ANTHROPIC_API_KEY is not set" in result.error_message
    assert result.inserted_count == 2
    assert [row[2] for row in _scores(conn)] == ["rules"]


def test_no_call_starts_without_time_for_it(connect_app_db) -> None:
    conn = connect_app_db()
    scorer = RecordingScorer()
    ticks = iter([0.0, 1.0] + [20.0] * 10)  # the fetch is quick, then only 10 s of the budget remain

    _watch(conn, "NBIS")
    fake = FakeFinnhub({"NBIS": NBIS_NEWS[:2]})
    ingest_news(_run(conn), conn, finnhub=fake.client(), now=NOW, make_scorer=lambda: scorer)
    fake.news["NBIS"] = NBIS_NEWS
    result = ingest_news(
        _run(conn), conn, finnhub=fake.client(), now=NOW, make_scorer=lambda: scorer, clock=lambda: next(ticks)
    )

    assert result.meta["scoring"] == {"claude": 0, "rules": 0, "deferred": 1}
    assert scorer.prompts == [] and _scores(conn) == []


def test_only_recent_stories_are_due(connect_app_db) -> None:
    conn = connect_app_db()
    ticks = iter([0.0, 1.0] + [20.0] * 10)  # no time left to judge, so 103 stays due
    _live_news(conn, clock=lambda: next(ticks))

    seen_now = datetime.now(UTC)
    assert [story.headline for story in due_stories(conn, seen_now, 50)] == [JUMPS]
    assert due_stories(conn, seen_now + timedelta(days=3), 50) == []
