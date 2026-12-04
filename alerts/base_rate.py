"""The base rate to show with an alert: what similar past events were followed by (ADR 0018).

The calculator stores base rates by kind of event, scope and filter setting (``base_rates``, written
daily by ``compute_base_rates``). An alert reads them here; nothing is calculated in the alert path.

* **Kind:** a Form 4 open-market purchase → ``insider_purchase``; an 8-K → one ``8k_item`` per high
  item it carries (1.01, 2.02, 4.02, 5.02).
* **Scope:** for a company that trades like one of the 500 most traded US stocks now, past filings
  of companies that did too (ADR 0034); otherwise, or when that has too few, the company's industry
  (its two-digit SIC major group, from its SEC record); otherwise the whole market (pooled). Each
  needs ``MIN_INDUSTRY_EVENTS`` past events with a 20-session result under the main filters.
  ``scope_label`` says which past filings the numbers are based on; every figure is compared with QQQ
  either way.

This is history, not a forecast: the text never says what to do.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from statistics import median
from typing import Any

from psycopg2.extensions import connection as Connection

from alerts.materiality import HIGH_8K_ITEMS
from filings.form_8k import item_title
from research.base_rates import LARGE_MIN_DAYS, LARGE_RANK, is_large

MIN_INDUSTRY_EVENTS = 30
REFERENCE_HORIZON = 20
_STATS = (
    "n",
    "mean",
    "median",
    "hit_rate",
    "ci_low",
    "ci_high",
    "months",
    "mean_gross_return",
    "mean_benchmark_return",
    "mean_cost",
    "mean_excess_vs_reference",
    "ended_early",
)


@dataclass(frozen=True)
class AlertBaseRate:
    event_kind: str
    event_key: str
    label: str  # "8-K item 2.02 Results of Operations and Financial Condition"
    scope: str  # "large", "industry" or "market"
    scope_label: str
    as_of: datetime
    # variant ("main", "none") → horizon ("1", "5", "20", "60") → stats, or None without results
    variants: dict[str, dict[str, dict[str, Any] | None]]

    def headline(self, variant: str = "main", horizon: int = REFERENCE_HORIZON) -> dict[str, Any] | None:
        return self.variants.get(variant, {}).get(str(horizon))


def history_line(rate: AlertBaseRate) -> str | None:
    """One plain sentence on what followed similar filings, from the 20-session main-filter result.

    Describes history only, never what to do (ground rule 7). None without a 20-session result.
    """
    stats = rate.headline()
    if stats is None:
        return None
    noun = "insider purchases" if rate.event_kind == "insider_purchase" else f"8-Ks with item {rate.event_key}"
    where = {
        "large": f"at the {LARGE_RANK} most traded US-listed companies",
        "industry": "in the same broad industry",
    }.get(rate.scope, "across all US-listed companies")
    line = (
        f"History: after {stats['n']:,} past {noun} {where}, the next {REFERENCE_HORIZON} sessions averaged "
        f"{stats['mean']:+.1%} vs QQQ after costs; {stats['hit_rate']:.0%} beat QQQ"
    )
    if stats["ci_low"] is not None and stats["ci_high"] is not None:
        line += f" (95% range {stats['ci_low']:+.1%} to {stats['ci_high']:+.1%})"
    return line + "."


def alert_kinds(form_type: str, items: list[str]) -> list[tuple[str, str, str]]:
    """(kind, key, label) for each high event in a filing."""
    if form_type == "4":
        return [("insider_purchase", "", "Insider open-market purchase")]
    if form_type == "8-K":
        present = {item.strip() for item in items}
        return [
            ("8k_item", item, f"8-K item {item} {item_title(item) or ''}".strip())
            for item in HIGH_8K_ITEMS
            if item in present
        ]
    return []


def _industry(conn: Connection, cik: str) -> tuple[str, str | None] | None:
    with conn.cursor() as cursor:
        cursor.execute("SELECT sic, sic_description FROM market_issuers WHERE cik = %s AND sic IS NOT NULL", (cik,))
        row = cursor.fetchone()
    if row is None or not row[0][:2].isdigit():
        return None
    return f"sic2:{row[0][:2]}", row[1]


def _rows(conn: Connection, kind: str, key: str, scopes: list[str]) -> dict[str, dict[str, dict[str, dict]]]:
    with conn.cursor() as cursor:
        cursor.execute(
            f"SELECT scope, variant, horizon, as_of, {', '.join(_STATS)} FROM base_rates "
            "WHERE event_kind = %s AND event_key = %s AND scope = ANY(%s)",
            (kind, key, scopes),
        )
        found: dict[str, dict[str, dict[str, dict]]] = {}
        for scope, variant, horizon, as_of, *stats in cursor.fetchall():
            found.setdefault(scope, {}).setdefault(variant, {})[str(horizon)] = {
                **dict(zip(_STATS, stats, strict=True)),
                "as_of": as_of,
            }
    return found


def large_now(conn: Connection, cik: str) -> bool:
    """Whether the company trades like one of the ``LARGE_RANK`` most traded US stocks now: its median
    traded value over its last 20 sessions against the median cutoff over those sessions (ADR 0034)."""
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT m.trading_date, m.volume * m.vwap
            FROM market_bars m
            WHERE m.symbol = (
                SELECT symbol FROM instruments
                WHERE cik = %s AND role = 'watchlist' AND asset_type = 'equity'
                ORDER BY active DESC, symbol LIMIT 1
            ) AND m.volume IS NOT NULL AND m.vwap IS NOT NULL
            ORDER BY m.trading_date DESC
            LIMIT 20
            """,
            (cik,),
        )
        own = cursor.fetchall()
        if len(own) < LARGE_MIN_DAYS:
            return False
        cursor.execute(
            """
            SELECT r.value FROM (
                SELECT m.volume * m.vwap AS value,
                       row_number() OVER (
                           PARTITION BY m.trading_date ORDER BY m.volume * m.vwap DESC, m.symbol
                       ) AS place
                FROM market_bars m
                WHERE m.trading_date = ANY(%s) AND m.volume IS NOT NULL AND m.vwap IS NOT NULL
            ) r WHERE r.place = %s
            """,
            ([day for day, _ in own], LARGE_RANK),
        )
        cutoffs = [float(row[0]) for row in cursor.fetchall()]
    return is_large(median(float(value) for _, value in own), cutoffs)


def base_rates_for(conn: Connection, *, form_type: str, items: list[str], cik: str) -> list[AlertBaseRate]:
    """The base rate for each high event in a filing about the company ``cik``; empty if none is stored.

    Large companies first, then the company's industry, then the whole market, each needing
    ``MIN_INDUSTRY_EVENTS`` past events with a 20-session main-filter result (ADR 0034)."""
    industry = _industry(conn, cik)
    large = large_now(conn, cik)
    results = []
    for kind, key, label in alert_kinds(form_type, items):
        scopes = ["market"] + ([industry[0]] if industry else []) + (["large"] if large else [])
        found = _rows(conn, kind, key, scopes)

        def enough(scope_key: str, found: dict = found) -> bool:
            reference = found.get(scope_key, {}).get("main", {}).get(str(REFERENCE_HORIZON))
            return bool(reference and reference["n"] >= MIN_INDUSTRY_EVENTS)

        fewer = f"fewer than {MIN_INDUSTRY_EVENTS}"
        if large and enough("large"):
            scope, chosen_key = "large", "large"
            scope_label = f"Based on past filings from the {LARGE_RANK} most traded US-listed companies"
        elif industry and enough(industry[0]):
            scope, chosen_key = "industry", industry[0]
            group = f"SIC group {industry[0][5:]}" + (f", which includes {industry[1]}" if industry[1] else "")
            if large:
                group += f"; {fewer} at large companies"
            scope_label = f"Based on past filings from companies in the same broad industry ({group})"
        else:
            scope, chosen_key = "market", "market"
            scope_label = "Based on past filings from all US-listed companies"
            if large and industry:
                scope_label += f" ({fewer} at large companies or in this company's industry, so pooled)"
            elif large:
                scope_label += f" ({fewer} at large companies, so pooled)"
            elif industry:
                scope_label += f" ({fewer} in this company's industry, so pooled)"
        chosen = found.get(chosen_key)
        if not chosen:
            continue
        as_of = next(stats["as_of"] for horizons in chosen.values() for stats in horizons.values())
        variants = {
            variant: {
                str(h): (
                    {k: v for k, v in chosen[variant][str(h)].items() if k != "as_of"}
                    if str(h) in chosen.get(variant, {})
                    else None
                )
                for h in (1, 5, 20, 60)
            }
            for variant in ("main", "none")
        }
        results.append(AlertBaseRate(kind, key, label, scope, scope_label, as_of, variants))
    return results
