# 0031: A daily digest to Slack at 17:30 New York time

Status: accepted, 1 Dec 2026 (owner merged #81). Built in M5 week 1; news joins it in week 2.

## Context

Slack gets only high alerts ([ADR 0008](0008-materiality-rules-v0.md), [ADR 0009](0009-slack-notifier.md)): on most days, nothing. That leaves two gaps:

- **Silence is ambiguous.** A quiet Slack channel can mean nothing happened, or that the poller stopped. The `task_run_failed` alarm catches failed runs, not a scheduler that stopped scheduling or a day of skipped polls.
- **Some filings matter without being high.** 8-K items 7.01 (Regulation FD disclosure) and 8.01 (other events) often carry a press release, such as trial results or a product launch, but are too broad to push. Today they show only on the Alerts page, and only if you look.

M5 adds news, most of which won't be pushed either (week 2). The PRD sets the shape: once a day at 17:30 New York time, every day including weekends, sent even when quiet, events only and no prices, with poll and event counts, and listing the watchlist's 7.01 and 8.01 items.

## Decision

**A scheduled task.** `send_daily_digest`, a `daily_time` schedule at 17:30 in `America/New_York` on all days ([ADR 0003](0003-scheduler-and-worker.md)), on the default worker. 17:30 comes after the 16:00 close and most after-hours earnings releases. It reports no prices, because Massive serves a day's bars only after New York midnight.

**What it covers: everything new since the last digest that was delivered.** The window runs from the last delivered digest's end to now. For the first one ever, it is the last 24 hours. Membership is by `events.first_seen_at` ([ADR 0029](0029-events-index.md)), not acceptance time, so a filing accepted at 17:20 but first seen at 17:31 lands in tomorrow's digest instead of falling between two. Backfilled rows (`is_backfill`) are never included. If a digest fails, nothing is lost: the next one starts where the last delivered one ended.

**What it says**, in this order, with Slack's own date formatting (`<!date^…>`, in the reader's zone) and ET beside it, as alerts do:

1. **Title:** "SentinelStream daily digest · Tue, Dec 8", and the window ("Filings by watchlist companies first seen since 17:30 ET Mon, Dec 7").
2. **Important:** each high event in the window, with its ticker, what it is and its Slack status ("alert sent 16:24 ET", "alert not sent: …"). The sent alert is repeated here so the day reads as a whole.
3. **Worth a look, not sent as alerts:** each watchlist 8-K that carries item 7.01 or 8.01 and isn't already under High, with its items, acceptance time and SEC link. From week 2, a company's own press releases that weren't pushed (a lower-confidence ticker link, say) join this section.
4. **Other new filings, counted:** the other new events per ticker and kind, each form with what it is in plain words ("AMZN: Form 4 (insider transaction) × 3 · ANT: Form 144 (insider's planned sale)"). From week 2, news gets a count per ticker and the first few headlines.
5. **Health:** the SEC poll's runs in the window by outcome ("SentinelStream checked SEC for new filings 288 times, all worked; last good check 17:25 ET"), and any other task's failed runs by name ("Other jobs that failed: …"). A poll count well under what the window allows (12 an hour) is called out in words, since that is how a stopped scheduler shows itself.

A quiet day is one line where the sections would be ("No new filings by watchlist companies since 17:30 ET Mon, Dec 7"), plus the health line, and is sent anyway. Lists are capped at 20 lines each, with "and N more", so the message stays within Slack's limits.

**No advice** (ground rule 7). The digest reports what was filed and published, in the same words as the Alerts list's descriptions. It never says what to do about it.

**Sent once per New York date.** A `digests` table is the outbox, like `alert_deliveries`:

```sql
CREATE TABLE digests (
  digest_date   DATE PRIMARY KEY,      -- the New York date it is for
  window_start  TIMESTAMPTZ NOT NULL,
  window_end    TIMESTAMPTZ NOT NULL,
  status        TEXT NOT NULL CHECK (status IN ('pending', 'delivered')),
  attempts      INTEGER NOT NULL DEFAULT 0,
  last_error    TEXT,
  delivered_at  TIMESTAMPTZ,
  message       JSONB NOT NULL,        -- what was sent, for the record and for tests
  task_run_id   BIGINT REFERENCES task_runs (id)
);
```

A run for a date that is already delivered ends `skipped`, so "Run now" or a rerun never sends a second digest. A failed send leaves the row `pending` with the error, and the run ends `failed`, which raises the existing alarm. "Run now" on the Tasks page retries it. If nobody does, the next day's digest covers both days. A run delayed past 17:30 (a deploy, a backlog) still sends, and says "sent late".

**Channel.** The same Slack webhook and channel as alerts, so one Do Not Disturb schedule covers both ([ADR 0009](0009-slack-notifier.md)). The `Notifier` interface gains `send_digest(digest)` beside `send(alert)`, so a later email or Telegram channel implements both. It sends through the same pacer, retries and `Retry-After` handling.

**As built (1 Dec 2026).** A digest's date is that of the latest 17:30 New York time at or before the run, so "Run now" the next morning retries yesterday's digest instead of sending today's early. It counts as late more than 30 minutes after 17:30. The task gets its first run time from the scheduler, so no digest is sent at deploy. "Failed runs" lists other tasks only: the poll's own failures are in the polls line, and a failed digest raises the alarm.

## Consequences

- Silence in Slack now means something: a missing digest at 17:30 is itself the signal that something stopped, and the polls line shows a gap before the alarm does.
- 7.01 and 8.01 filings, and from week 2 unpushed news, get one daily look without adding to the pushed alerts.
- The digest depends on `events`, so it ships after `events` in week 1.
- Each digest is stored with its window and message, so a test, or a question later, can see exactly what was sent and why.
- A day's digest can't contain prices or returns; those stay on the pages that show them.

**Wording, 2 Dec 2026.** After the first digest (1 Dec), the owner found it hard to read without knowing the app. Section titles now say what each holds ("Important", "Worth a look, not sent as alerts", "Other new filings", "Health"), forms carry a plain description ("Form 4 (insider transaction)"), and the polls line reads as a sentence. The content and the order are unchanged.

**News, 2 Dec 2026 ([ADR 0032](0032-news.md)).** After the filing sections come three for news, from live stories first seen in the window: **Important news** (judged High, each saying whether its alert was sent and, if not, why), **News worth a look** (judged Medium), and **Other news about the companies** (a count of the remaining stories *about* each company; stories that only mention one are left out as noise). Under Health, a second line says how the news poll ran ("SentinelStream checked for news 288 times, all worked."), and from 4 Dec 2026 a third says how late news was, Finnhub's part and SentinelStream's apart (ADR 0032, *Measured, 4 Dec 2026*). The subtitle reads "Filings and news about watchlist companies first seen since …". Backfilled news is never in a digest.
