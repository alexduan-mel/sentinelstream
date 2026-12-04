"""Slack incoming-webhook notifier (ADR 0009).

The webhook URL is a secret: anyone holding it can post to the channel. It comes from
``SLACK_WEBHOOK_URL`` (on EC2 a Parameter Store SecureString), is never logged, and is scrubbed from
any error text that could reach ``task_runs``.

Slack allows about one message a second per webhook and answers a breach with 429 and
``Retry-After``; both are honoured through the shared ``ingestion.http`` helpers. A 200 with body
``ok`` is the only success. Other answers (``invalid_payload``, ``no_service`` for a removed webhook,
``channel_is_archived``) become a ``NotifierError`` naming Slack's reason.
"""

from __future__ import annotations

import os
import re
from datetime import datetime

import httpx

from alerts.news_importance import quote_in
from alerts.notifier import (
    Alert,
    Digest,
    DigestCount,
    DigestItem,
    DigestNews,
    DigestNewsCount,
    DigestNewsDelay,
    DigestPolls,
    NewsAlert,
    NotifierConfigError,
    NotifierError,
)
from ingestion.http import Pacer, send_with_retries
from ingestion.market_calendar import NEW_YORK

CHANNEL = "slack"
WEBHOOK_PREFIX = "https://hooks.slack.com/"
TIMEOUT = httpx.Timeout(10.0, connect=5.0)
SHARED_PACER = Pacer(1.0)


def webhook_url_from_env() -> str:
    value = os.getenv("SLACK_WEBHOOK_URL", "").strip()
    if not value:
        raise NotifierConfigError(
            "SLACK_WEBHOOK_URL is not set; create a Slack incoming webhook and store it in Parameter Store "
            "as /sentinelstream/SLACK_WEBHOOK_URL (SecureString)"
        )
    if not value.startswith(WEBHOOK_PREFIX):
        raise NotifierConfigError(f"SLACK_WEBHOOK_URL must be a Slack incoming webhook URL ({WEBHOOK_PREFIX}...)")
    return value


def _escape(text: str) -> str:
    """Slack mrkdwn treats &, < and > as control characters."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _eastern(when: datetime) -> str:
    local = when.astimezone(NEW_YORK)
    return f"{local:%b} {local.day}, {local:%H:%M} ET"


def _accepted(when: datetime) -> str:
    """Each reader's own time (Slack renders ``<!date>`` in the zone of their Slack profile, daylight
    saving included), then the market's clock in US Eastern. Clients that cannot render the token show
    the fallback after ``|``."""
    eastern = _eastern(when)
    return f"<!date^{int(when.timestamp())}^{{date_short_pretty}} at {{time}}|{eastern}> ({eastern})"


def format_message(alert: Alert) -> str:
    """The alert as Slack mrkdwn: tickers, form and what matched, then the acceptance time and link.

    Only facts from the filing and the rule that matched; no advice (ground rule 7).
    """
    tickers = ", ".join(f"*{_escape(ticker)}*" for ticker in alert.tickers)
    form = "Form 4" if alert.form_type == "4" else alert.form_type
    lines = [f"{tickers} · {_escape(form)}"]
    lines.extend(_escape(reason) for reason in alert.reasons)
    lines.extend(f"_{_escape(line)}_" for line in alert.history)
    lines.append(f"Accepted {_accepted(alert.accepted_at)} · <{alert.sec_url}|Filing on SEC>")
    return "\n".join(lines)


def payload(alert: Alert) -> dict[str, object]:
    return {"text": format_message(alert), "unfurl_links": False, "unfurl_media": False}


# --- news (ADR 0032) -------------------------------------------------------------------------------


def _outlets(outlets: tuple[str, ...]) -> str:
    if len(outlets) <= 2:
        return " + ".join(outlets)
    return f"{outlets[0]} + {len(outlets) - 1} more"


QUOTE_WORDS = 15  # a longer quote from the summary is cut, with "…"


def format_news(news: NewsAlert) -> str:
    """A news alert in two lines: "News" first, so it can't be taken for a filing, and the headline; then
    the kind of event, what the headline leaves out, the quote it rests on when that isn't the headline
    itself, and when and where it was published. No advice (ground rule 7)."""
    headline = _escape(news.headline)
    title = f"<{news.url}|{headline}>" if news.url else headline
    details = [_escape(news.event), _escape(news.reason.strip().rstrip("."))]
    if news.evidence and not quote_in(news.evidence, news.headline):
        words = news.evidence.split()
        quote = " ".join(words[:QUOTE_WORDS]) + ("…" if len(words) > QUOTE_WORDS else "")
        details.append(f"“{_escape(quote)}”")
    when = _clock(news.published_at)
    details.append(f"{when}, {_escape(_outlets(news.outlets))}" if news.outlets else when)
    return f"*News · {_escape(news.ticker)}* · {title}\n" + " · ".join(details)


def news_payload(news: NewsAlert) -> dict[str, object]:
    return {"text": format_news(news), "unfurl_links": False, "unfurl_media": False}


# --- the daily digest (ADR 0031) -------------------------------------------------------------------

DIGEST_LINES = 20  # per list, so the message stays well inside Slack's limits


# What a form is, in plain words, for the digest's counts. Forms not listed show their name alone.
FORM_MEANINGS = {
    "3": "new insider",
    "4": "insider transaction",
    "4/A": "insider transaction, corrected",
    "5": "insider annual report",
    "144": "insider's planned sale",
    "8-K": "company event",
    "8-K/A": "company event, corrected",
    "6-K": "company event",
    "10-Q": "quarterly report",
    "10-K": "annual report",
    "20-F": "annual report",
    "DEF 14A": "shareholder meeting",
    "S-8": "employee share plan",
    "SC 13G": "5%+ shareholder",
    "SC 13G/A": "5%+ shareholder, update",
    "SC 13D": "5%+ shareholder, active",
    "SC 13D/A": "5%+ shareholder, active, update",
}


def form_label(form_type: str) -> str:
    """Numbered forms get "Form" (Form 4, Form 144, Form 4/A); named ones (8-K, 10-Q, SC 13G) don't."""
    return f"Form {form_type}" if re.fullmatch(r"[0-9]+(/A)?", form_type) else form_type


def form_with_meaning(form_type: str) -> str:
    """``Form 4 (insider transaction)``: the form's name, and what it is when known."""
    meaning = FORM_MEANINGS.get(form_type)
    return f"{form_label(form_type)} ({meaning})" if meaning else form_label(form_type)


def _clock(when: datetime) -> str:
    local = when.astimezone(NEW_YORK)
    return f"{local:%H:%M} ET"


def _delivery(item: DigestItem | DigestNews) -> str:
    if item.delivery == "delivered" and item.delivered_at is not None:
        return f"alert sent {_clock(item.delivered_at)}"
    if item.delivery == "skipped":
        return f"alert not sent: {_escape(item.delivery_detail or 'skipped')}"
    if item.delivery == "pending":
        return "alert waiting to send" + (f" ({_escape(item.delivery_detail)})" if item.delivery_detail else "")
    return "alert not queued yet"


def _item_line(item: DigestItem, *, with_delivery: bool) -> str:
    tickers = ", ".join(f"*{_escape(ticker)}*" for ticker in item.tickers) or "—"
    parts = [tickers, _escape(form_label(item.form_type)), *(_escape(line) for line in item.lines)]
    parts.append(f"accepted {_accepted(item.accepted_at)}")
    if with_delivery:
        parts.append(_delivery(item))
    parts.append(f"<{item.sec_url}|Filing on SEC>")
    return "• " + " · ".join(parts)


def _capped(lines: list[str]) -> list[str]:
    if len(lines) <= DIGEST_LINES:
        return lines
    return [*lines[:DIGEST_LINES], f"_and {len(lines) - DIGEST_LINES} more on the Events page_"]


def format_digest(digest: Digest) -> str:
    """The digest as Slack mrkdwn: high events, unpushed 7.01 and 8.01 items, counts, then health.

    Only what was filed and how the poll ran; no prices and no advice (ground rule 7). Written to be read
    without knowing the app: each section says what it holds, and forms say what they are.
    """
    day = digest.digest_date
    start = digest.window_start.astimezone(NEW_YORK)
    since = f"{start:%H:%M} ET {start:%a}, {start:%b} {start.day}"
    title = f"*SentinelStream daily digest · {day:%a}, {day:%b} {day.day}*"
    if digest.late:
        title += f" · sent late, at {_clock(digest.window_end)}"
    lines = [title, f"_Filings and news about watchlist companies first seen since {since}_"]

    if digest.quiet:
        lines += ["", f"No new filings or news about watchlist companies since {since}."]
    elif digest.no_filings:
        lines += ["", f"No new filings by watchlist companies since {since}."]
    if digest.high:
        lines += [
            "",
            "*Important* (filings the alert rules push to Slack)",
            *_capped([_item_line(item, with_delivery=True) for item in digest.high]),
        ]
    if digest.worth_a_look:
        lines += [
            "",
            "*Worth a look, not sent as alerts* (8-K item 7.01: a public disclosure, 8.01: other events)",
            *_capped([_item_line(item, with_delivery=False) for item in digest.worth_a_look]),
        ]
    if digest.counts:
        counts = [_count(c) for c in digest.counts]
        shown = " · ".join(counts[:DIGEST_LINES])
        if len(counts) > DIGEST_LINES:
            shown += f" · and {len(counts) - DIGEST_LINES} more"
        lines += ["", "*Other new filings* (counted only; listed on the Events page, under Filings)", shown]
    if digest.news_high:
        lines += [
            "",
            "*Important news* (judged High; each says whether its alert was sent)",
            *_capped([_news_line(item, with_delivery=True) for item in digest.news_high]),
        ]
    if digest.news_worth:
        lines += [
            "",
            "*News worth a look* (judged Medium, not sent as alerts)",
            *_capped([_news_line(item, with_delivery=False) for item in digest.news_worth]),
        ]
    if digest.news_counts:
        counted = " · ".join(_news_count(c) for c in digest.news_counts[:DIGEST_LINES])
        lines += ["", "*Other news about the companies* (counted only; on the Events page, under News)", counted]

    lines += ["", _health(digest.polls)]
    polls = digest.polls
    if polls.looks_stopped:
        lines.append(
            f"Only {polls.runs} checks ran where about {polls.expected} were due (one every 5 minutes): "
            "the scheduler or a worker may have stopped."
        )
    if digest.news_polls is not None:
        lines.append(_news_health(digest.news_polls))
    if digest.news_delay is not None and (delay := _news_delay(digest.news_delay)):
        lines.append(delay)
    if polls.failed_tasks:
        failed = ", ".join(f"{_escape(task)} ({count})" for task, count in sorted(polls.failed_tasks.items()))
        lines.append(f"*Other jobs that failed:* {failed}")
    if digest.news_polls is not None:
        lines.append("_News alerts can be switched off in the app: Events › News._")
    return "\n".join(lines)


def _news_line(item: DigestNews, *, with_delivery: bool) -> str:
    tickers = ", ".join(f"*{_escape(ticker)}*" for ticker in item.tickers) or "—"
    headline = _escape(item.headline)
    parts = [tickers, f"<{item.url}|{headline}>" if item.url else headline]
    if item.event:
        parts.append(_escape(item.event))
    if with_delivery:
        parts.append(_delivery(item))
    return "• " + " · ".join(parts)


def _news_count(count: DigestNewsCount) -> str:
    return f"{_escape(count.ticker)}: {count.count} {'story' if count.count == 1 else 'stories'}"


def _news_health(polls: DigestPolls) -> str:
    """The news poll, in the same words as the SEC line."""
    if polls.runs == 0:
        return "SentinelStream did not check for news in this window."
    if polls.succeeded == polls.runs:
        outcome = "all worked" if polls.runs > 1 else "it worked"
    else:
        others = ", ".join(f"{count} {status}" for status, count in sorted(polls.other_statuses.items()))
        outcome = f"{polls.succeeded} worked ({others})"
    times = "once" if polls.runs == 1 else f"{polls.runs} times"
    line = f"SentinelStream checked for news {times}, {outcome}."
    if polls.looks_stopped:
        line += f" About {polls.expected} checks were due, so news polling may have stopped."
    return line


def _minutes(value: float) -> str:
    if value < 1:
        return "under a minute"
    whole = round(value)
    return "1 minute" if whole == 1 else f"{whole} minutes"


def _news_delay(delay: DigestNewsDelay) -> str:
    """How late news was: Finnhub's part, then ours (ADR 0032). Empty when nothing was measured."""
    parts = []
    if delay.finnhub_median_minutes is not None:
        articles = "article" if delay.finnhub_articles == 1 else "articles"
        parts.append(
            f"News reached Finnhub a median of {_minutes(delay.finnhub_median_minutes)} after it was published "
            f"({delay.finnhub_articles} {articles})."
        )
    if delay.our_median_minutes is not None:
        alerts = "news alert" if delay.alerts_sent == 1 else "news alerts"
        parts.append(
            f"SentinelStream sent {delay.alerts_sent} {alerts} a median of {_minutes(delay.our_median_minutes)} "
            "after first seeing the story."
        )
    return " ".join(parts)


def _count(count: DigestCount) -> str:
    """``AMZN: Form 4 (insider transaction) × 2``; a single filing has no count."""
    text = f"{_escape(count.ticker)}: {_escape(form_with_meaning(count.form_type))}"
    return text if count.count == 1 else f"{text} × {count.count}"


def _health(polls: DigestPolls) -> str:
    """How the 5-minute check for new SEC filings ran: an empty digest then means a quiet day, not a stop."""
    if polls.runs == 0:
        return "*Health:* SentinelStream did not check SEC for new filings in this window."
    if polls.succeeded == polls.runs:
        outcome = "all worked" if polls.runs > 1 else "it worked"
    else:
        others = ", ".join(f"{count} {status}" for status, count in sorted(polls.other_statuses.items()))
        outcome = f"{polls.succeeded} worked ({others})"
    times = "once" if polls.runs == 1 else f"{polls.runs} times"
    line = f"*Health:* SentinelStream checked SEC for new filings {times}, {outcome}"
    if polls.last_succeeded_at is not None:
        line += f"; last good check {_clock(polls.last_succeeded_at)}"
    return line + "."


def digest_payload(digest: Digest) -> dict[str, object]:
    return {"text": format_digest(digest), "unfurl_links": False, "unfurl_media": False}


class SlackNotifier:
    channel = CHANNEL

    def __init__(
        self,
        webhook_url: str,
        *,
        transport: httpx.BaseTransport | None = None,
        pacer: Pacer = SHARED_PACER,
        base_delay: float = 1.0,
    ) -> None:
        self._url = webhook_url
        self._pacer = pacer
        self._base_delay = base_delay
        self._http = httpx.Client(timeout=TIMEOUT, follow_redirects=False, transport=transport)

    @classmethod
    def from_env(cls) -> SlackNotifier:
        return cls(webhook_url_from_env())

    def close(self) -> None:
        self._http.close()

    def _scrub(self, text: str) -> str:
        return text.replace(self._url, "<SLACK_WEBHOOK_URL>")

    def send(self, alert: Alert) -> None:
        self._post(payload(alert))

    def send_digest(self, digest: Digest) -> None:
        self._post(digest_payload(digest))

    def send_news(self, news: NewsAlert) -> None:
        self._post(news_payload(news))

    def _post(self, body: dict[str, object]) -> None:
        try:
            response = send_with_retries(
                lambda: self._http.post(self._url, json=body),
                pacer=self._pacer,
                base_delay=self._base_delay,
                describe="slack_webhook",
            )
        except httpx.TransportError as exc:
            raise NotifierError(self._scrub(f"Slack request failed: {type(exc).__name__}: {exc}")) from None
        answer = response.text.strip()
        if response.status_code == 200 and answer == "ok":
            return
        reason = self._scrub(answer[:200]) or "no body"
        raise NotifierError(f"Slack answered HTTP {response.status_code}: {reason}")
