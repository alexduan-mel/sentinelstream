"""The ``events`` index: one row per watchlist item and ticker, whatever the source (ADR 0029).

An event says "this item, from this source, concerns this ticker, and became public at this time".
The item stays in its source table and ``payload_ref`` is its key there. Writers add events in the
same transaction as the source row, so the two never disagree, and with ``ON CONFLICT DO NOTHING``,
so a rerun adds nothing.
"""

from __future__ import annotations

from psycopg2.extensions import cursor as Cursor

SEC_SOURCE = "sec"
SEC_FILING = "sec_filing"
NEWS_SOURCE = "finnhub"  # ADR 0032; news rows are written by ingestion.news
NEWS = "news"

# The ticker is the one the Alerts list shows for a link's CIK: an active watchlist symbol first,
# then any other. A link whose CIK has no instrument gets no event. Rows go in filing order, so
# event ids follow filings.id and break ties in acceptance time the same way the list always has.
_RECORD_SEC = f"""
    INSERT INTO events (source, event_type, payload_ref, ticker, link_confidence, published_at, first_seen_at,
                        known_at, is_backfill, task_run_id)
    SELECT '{SEC_SOURCE}', '{SEC_FILING}', l.accession_no, ticker.symbol, 1.00, f.accepted_at, l.first_seen_at,
           f.accepted_at, l.is_backfill, l.task_run_id
    FROM filing_issuers l
    JOIN filings f ON f.accession_no = l.accession_no
    CROSS JOIN LATERAL (
        SELECT symbol FROM instruments i
        WHERE i.cik = l.cik
        ORDER BY (i.active AND i.role = 'watchlist') DESC, i.symbol
        LIMIT 1
    ) ticker
    WHERE (l.accession_no, l.cik) IN (SELECT * FROM unnest(%s::text[], %s::text[]))
    ORDER BY f.id, l.cik
    ON CONFLICT (source, payload_ref, ticker) DO NOTHING
"""


def record_sec_events(cursor: Cursor, links: list[tuple[str, str]]) -> int:
    """Add the event for each (accession number, CIK) filing link that lacks one; returns how many.

    Call it in the transaction that writes the links. Times and the backfill flag are the link's
    own: published and known at EDGAR acceptance, first seen when the link was stored.
    """
    if not links:
        return 0
    accessions, ciks = zip(*links, strict=True)
    cursor.execute(_RECORD_SEC, (list(accessions), list(ciks)))
    return cursor.rowcount
