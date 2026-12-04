"""The notifier interface: what an alert or a daily digest carries and what a channel must do with it
(ADR 0009, ADR 0031).

Slack is the only channel in M1 (``alerts.slack``). Email or Telegram can be added later as another
``Notifier`` with its own ``channel`` name; deliveries are recorded and deduplicated per channel, so a
new channel does not resend what Slack already had.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol


class NotifierConfigError(RuntimeError):
    """The channel is not configured (a missing or malformed setting). Nothing was sent."""


class NotifierError(RuntimeError):
    """The channel did not accept the alert. It stays pending and is retried on a later run."""


@dataclass(frozen=True)
class AlertIssuer:
    """One linked issuer the alert is high for, with the rule's reason."""

    ticker: str
    reason: str


@dataclass(frozen=True)
class Alert:
    accession_no: str
    form_type: str
    accepted_at: datetime
    sec_url: str
    issuers: tuple[AlertIssuer, ...]
    # Plain-text base-rate lines (alerts.base_rate.history_line): what followed similar filings.
    history: tuple[str, ...] = ()

    @property
    def tickers(self) -> list[str]:
        return [issuer.ticker for issuer in self.issuers]

    @property
    def reasons(self) -> list[str]:
        """Distinct reasons in issuer order: co-registrants on one 8-K share the same items."""
        return list(dict.fromkeys(issuer.reason for issuer in self.issuers))


@dataclass(frozen=True)
class NewsAlert:
    """A news story judged important for a company it is about (ADR 0032)."""

    story_id: int
    ticker: str
    headline: str
    url: str | None
    outlets: tuple[str, ...]
    published_at: datetime
    first_seen_at: datetime
    event: str  # the kind of event, in plain words
    reason: str
    evidence: str | None
    judged_by: str  # "Claude Haiku" or "keyword rules"


@dataclass(frozen=True)
class DigestItem:
    """One filing (later, one story) in a digest section."""

    accession_no: str
    tickers: tuple[str, ...]
    form_type: str
    lines: tuple[str, ...]  # what it is: the rule's reason, or its 8-K items with titles
    accepted_at: datetime
    sec_url: str
    # Slack delivery, for a high item: pending, delivered or skipped (None: never queued).
    delivery: str | None = None
    delivered_at: datetime | None = None
    delivery_detail: str | None = None


@dataclass(frozen=True)
class DigestCount:
    ticker: str
    form_type: str
    count: int


@dataclass(frozen=True)
class DigestPolls:
    """The SEC poll's runs in the window, and other tasks' failures."""

    runs: int
    succeeded: int
    expected: int  # what a 5-minute schedule allows in the window
    last_succeeded_at: datetime | None
    other_statuses: dict[str, int] = field(default_factory=dict)  # partial, failed, skipped...
    failed_tasks: dict[str, int] = field(default_factory=dict)  # other tasks' failed runs by task_id

    @property
    def looks_stopped(self) -> bool:
        """Well under what the schedule allows: how a stopped scheduler shows itself."""
        return self.runs < 0.8 * self.expected


@dataclass(frozen=True)
class DigestNews:
    """One news story in a digest section (ADR 0032)."""

    story_id: int
    tickers: tuple[str, ...]
    headline: str
    url: str | None
    event: str  # the kind of event, in plain words
    published_at: datetime
    # Slack delivery, for a story judged high: pending, delivered or skipped (None: never queued).
    delivery: str | None = None
    delivered_at: datetime | None = None
    delivery_detail: str | None = None


@dataclass(frozen=True)
class DigestNewsCount:
    ticker: str
    count: int


@dataclass(frozen=True)
class DigestNewsDelay:
    """How late news reached Slack in the window, in two parts (ADR 0032, Measuring it).

    Finnhub's part: from an article's publish time to our first sight of it, for live articles with a
    precise time first seen in the window. Our part: from a story's first sight to its Slack alert, for
    alerts sent in the window. Only our part is held to the 15-minute target (owner's choice, 4 Dec 2026).
    """

    finnhub_articles: int
    finnhub_median_minutes: float | None
    alerts_sent: int
    our_median_minutes: float | None


@dataclass(frozen=True)
class Digest:
    digest_date: date  # the New York date it is for
    window_start: datetime
    window_end: datetime
    late: bool
    high: tuple[DigestItem, ...]
    worth_a_look: tuple[DigestItem, ...]  # 8-K items 7.01 and 8.01 that were not pushed
    counts: tuple[DigestCount, ...]  # everything else new, by ticker and form
    polls: DigestPolls
    # News (ADR 0032): stories judged high, stories judged medium, and a count of the other stories
    # about each company. Backfilled news is never in a digest.
    news_high: tuple[DigestNews, ...] = ()
    news_worth: tuple[DigestNews, ...] = ()
    news_counts: tuple[DigestNewsCount, ...] = ()
    news_polls: DigestPolls | None = None
    news_delay: DigestNewsDelay | None = None

    @property
    def no_filings(self) -> bool:
        return not (self.high or self.worth_a_look or self.counts)

    @property
    def quiet(self) -> bool:
        return self.no_filings and not (self.news_high or self.news_worth or self.news_counts)


class Notifier(Protocol):
    channel: str

    def send(self, alert: Alert) -> None:
        """Deliver one alert. Raises ``NotifierError`` if the channel did not accept it."""

    def send_digest(self, digest: Digest) -> None:
        """Deliver the daily digest. Raises ``NotifierError`` if the channel did not accept it."""

    def send_news(self, news: NewsAlert) -> None:
        """Deliver one important news story. Raises ``NotifierError`` if the channel did not accept it."""

    def close(self) -> None: ...
