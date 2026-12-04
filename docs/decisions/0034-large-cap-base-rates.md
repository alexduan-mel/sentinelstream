# 0034: A large-cap base-rate scope

Status: accepted, 4 Dec 2026 (owner merged #106, top 500). Built in M5 week 4.

## Context

An alert's base rate says what followed similar past events ([ADR 0018](0018-alert-base-rates.md)). It comes from one of two scopes: the company's industry (its two-digit SIC group) when that has at least 30 past events, otherwise the whole market.

Every company on the watchlist is among the largest in the US: NVDA, AMZN, GOOGL, MSFT, SPCX, ANT and NBIS. Both scopes are mostly small companies, because most listed companies are small: an industry group such as SIC 36 holds a few giants and hundreds of small ones. What follows an insider purchase or an 8-K at a small company is a poor guide for a giant: small stocks react more, trade less, and cost more to trade. The M5 plan therefore asks for "a large-cap base-rate scope beside `market` and `sic2`, cut by traded value from market bars measured before each event, so an alert on a large company shows a large-cap base rate".

Size could be measured by market value (price × shares), but point-in-time share counts aren't in the free data for every company (XBRL gives them for SEC filers, irregularly, and not for most foreign issuers). Traded value (price × volume) is in the market-wide bars for every stock and every day, as traded and point in time (ADR 0012), and the calculator already measures it before each event for its $1M-a-day filter (ADR 0015).

## Decision

**What counts as large.** A company is large at an event when its **median daily traded value over the 20 sessions before entry** (the calculator's existing measure) is at least the **median, over the same 20 sessions, of each day's 500th-largest traded value** across all US-listed stocks. In words: it trades like one of the 500 most traded US stocks at the time. That is about the size of the S&P 500 by trading, without needing index membership (which isn't free point in time).

- **Relative, not a dollar amount.** A fixed cut such as "$500M a day" would drift as markets grow and as volume swings; a rank keeps the same meaning over the two years of history.
- **Measured before the event**, from bars known before entry, like every filter (ground rule 2). A company can be large for one event and not for another.
- **The cutoffs** are one number per trading day: the 500th-largest traded value that day. The base-rate run reads them through the as-of layer in one query (`AsOf.traded_value_cutoffs(rank=500)`, filtered by `known_at`), so no new stored table is needed.

**A third scope, `large`.** The daily base-rate run stores every kind of event for `large` too, beside `market` and `sic2:NN`, with both filter settings and all four horizons. Industry × large isn't stored: within one industry, large companies give too few events.

**Which one an alert shows.** In this order, each needing at least 30 past events with a 20-session result under the main filters:

1. **Large**, when the alert's company is large now (its last 20 sessions against the last 20 cutoffs);
2. its **industry**;
3. the **whole market**, pooled.

The label says which: "Based on past filings from the 500 most traded US-listed companies". When a large company's scope falls back, the label says so ("fewer than 30 at large companies, so …"), as industry does today.

## Alternatives considered

- **Market value from XBRL share counts.** Closer to "large-cap" as usually meant, but share counts arrive irregularly and are missing for many foreign issuers; it would need its own point-in-time handling.
- **A fixed dollar cut** (for example $250M or $500M a day). Simpler, but drifts with market volume.
- **Top 1,000 instead of 500.** Bigger samples for rare events such as insider purchases at large companies; a little less like the watchlist. A setting: if `large` falls back to industry or market for most kinds, the next version can widen it.
- **Large within the company's industry.** The most alike, but the samples would be tiny.

## Consequences

- About 5 kinds × 2 settings × 4 horizons = 40 more rows a day.
- Insider open-market purchases are rare at large companies, so `large` may fall back for them. Each row's `n` and range show how much rests on it; the label says when it fell back.
- Alerts on the watchlist's companies should mostly show `large`. A watchlist company that later trades less than the top 500 (a smaller company added later) gets industry or market, as now.
- **Testing:** the cutoff reader is point in time (a day's bars can't count before they are known); a company just above and just below the cutoff; `large` rows are stored for every kind; the alert's choice order and labels, including the fall-backs.

## Rollout

One PR: the as-of reader for cutoffs, the `large` scope in the daily run, the alert's choice and label, and the Alert detail and Slack wording. Then tick the large-cap box once an alert on a watchlist company shows a `large` base rate on prod.

**As built (4 Dec 2026).** `AsOf.traded_value_cutoffs(rank)` ranks each day's bars by volume × VWAP and keeps days closed before `as_of`. Every bar of a day becomes known at that day's close, so ranking within a day can't see later data. `research/base_rates.py` marks each outcome `large` (at least 10 cutoff days in the window), and the daily run stores the `large` scope. Migration 040 widens `base_rates`' scope check, which allowed only `market` and `sic2:NN`. The alert side (`alerts/base_rate.py`, `large_now`) compares the company's last 20 sessions with the same cutoff. The large-cap box is ticked once an alert on a watchlist company shows a `large` base rate on prod.
