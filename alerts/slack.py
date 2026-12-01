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

from alerts.notifier import Alert, Digest, DigestItem, NotifierConfigError, NotifierError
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


# --- the daily digest (ADR 0031) -------------------------------------------------------------------

DIGEST_LINES = 20  # per list, so the message stays well inside Slack's limits


def form_label(form_type: str) -> str:
    """Numbered forms get "Form" (Form 4, Form 144, Form 4/A); named ones (8-K, 10-Q, SC 13G) don't."""
    return f"Form {form_type}" if re.fullmatch(r"[0-9]+(/A)?", form_type) else form_type


def _clock(when: datetime) -> str:
    local = when.astimezone(NEW_YORK)
    return f"{local:%H:%M} ET"


def _delivery(item: DigestItem) -> str:
    if item.delivery == "delivered" and item.delivered_at is not None:
        return f"pushed {_clock(item.delivered_at)}"
    if item.delivery == "skipped":
        return f"not pushed: {_escape(item.delivery_detail or 'skipped')}"
    if item.delivery == "pending":
        return "queued for Slack" + (f" ({_escape(item.delivery_detail)})" if item.delivery_detail else "")
    return "not queued for Slack yet"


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
    return [*lines[:DIGEST_LINES], f"_and {len(lines) - DIGEST_LINES} more on the Alerts page_"]


def format_digest(digest: Digest) -> str:
    """The digest as Slack mrkdwn: high events, unpushed 7.01 and 8.01 items, counts, then polls.

    Only what was filed and how the poll ran; no prices and no advice (ground rule 7).
    """
    day = digest.digest_date
    start = digest.window_start.astimezone(NEW_YORK)
    since = f"{start:%H:%M} ET {start:%a}, {start:%b} {start.day}"
    title = f"*SentinelStream daily digest · {day:%a}, {day:%b} {day.day}*"
    if digest.late:
        title += f" · sent late, at {_clock(digest.window_end)}"
    lines = [title, f"_New for the watchlist since {since}_"]

    if digest.quiet:
        lines += ["", f"Nothing new for the watchlist since {since}."]
    if digest.high:
        lines += ["", "*High*", *_capped([_item_line(item, with_delivery=True) for item in digest.high])]
    if digest.worth_a_look:
        lines += [
            "",
            "*Not pushed, worth a look* (8-K items 7.01 and 8.01)",
            *_capped([_item_line(item, with_delivery=False) for item in digest.worth_a_look]),
        ]
    if digest.counts:
        counts = [f"{_escape(c.ticker)}: {c.count} {_escape(form_label(c.form_type))}" for c in digest.counts]
        shown = " · ".join(counts[:DIGEST_LINES])
        if len(counts) > DIGEST_LINES:
            shown += f" · and {len(counts) - DIGEST_LINES} more"
        lines += ["", "*Everything else*", shown]

    polls = digest.polls
    poll_line = f"*SEC polls:* {polls.succeeded} of {polls.runs} succeeded"
    others = ", ".join(f"{count} {status}" for status, count in sorted(polls.other_statuses.items()))
    if others:
        poll_line += f" ({others})"
    if polls.last_succeeded_at is not None:
        poll_line += f", last at {_clock(polls.last_succeeded_at)}"
    lines += ["", poll_line]
    if polls.looks_stopped:
        lines.append(
            f"Only {polls.runs} SEC polls ran in this window, where about {polls.expected} were due: "
            "the scheduler or worker may have stopped."
        )
    if polls.failed_tasks:
        failed = ", ".join(f"{_escape(task)} ({count})" for task, count in sorted(polls.failed_tasks.items()))
        lines.append(f"*Failed runs:* {failed}")
    return "\n".join(lines)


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
