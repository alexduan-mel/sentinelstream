"""SEC client, filing normalisation, issuer identity and the ``ingest_sec_filings`` handler.

All SEC traffic goes to an ``httpx.MockTransport``; no test touches the network.
"""

from __future__ import annotations

import gzip
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from ingestion.http import Pacer
from ingestion.sec_client import SecClient, SecConfigurationError, SecError, user_agent_from_env
from ingestion.sec_filings import (
    ingest_sec_filings,
    normalise_recent_filings,
    outside_edgar_hours,
    parse_acceptance,
)
from ingestion.sec_identity import IdentityError, detect_filer_type, resolve_issuer
from orchestration.task_runs import TaskRun, enqueue_run
from tests.form4_xml import form4, transaction

UA = "SentinelStream tests@example.com"
NVDA_CIK = "0001045810"
NBIS_CIK = "0001513845"
NEW_YORK = ZoneInfo("America/New_York")


def _filing(accession: str, form: str, accepted: str, *, filed: str, items: str = "", doc: str = "doc.htm") -> dict:
    return {
        "accessionNumber": accession,
        "filingDate": filed,
        "reportDate": "",
        "acceptanceDateTime": accepted,
        "form": form,
        "items": items,
        "primaryDocument": doc,
        "isXBRL": 1 if form in ("10-K", "10-Q", "8-K") else 0,
    }


def _submissions(name: str, tickers: list[str], filings: list[dict], *, entity_type: str = "operating") -> dict:
    # Real records carry entityType; resolution ignores it (see test_a_new_issuer_labelled_other_resolves).
    recent = {key: [f[key] for f in filings] for key in _filing("0000000000-00-000000", "x", "", filed="").keys()}
    return {"name": name, "tickers": tickers, "entityType": entity_type, "filings": {"recent": recent}}


TICKER_MAP = {
    "fields": ["cik", "name", "ticker", "exchange"],
    "data": [
        [1045810, "NVIDIA CORP", "NVDA", "Nasdaq"],
        [1513845, "Nebius Group N.V.", "NBIS", "Nasdaq"],
        [9999999, "Example Fund Trust", "ANT", "NYSE"],  # fictional: a fund holding the ticker
    ],
}

NVDA_FILINGS = [
    _filing("0001045810-26-000101", "8-K", "2026-11-19T21:05:12.000Z", filed="2026-11-19", items="2.02,9.01"),
    _filing("0001045810-26-000100", "10-Q", "2026-11-19T21:20:00.000Z", filed="2026-11-19"),
    _filing("0001045810-26-000099", "4", "2026-11-18T23:40:00.000Z", filed="2026-11-18", doc="xslF345X05/form4.xml"),
]
NBIS_FILINGS = [
    _filing("0001513845-26-000040", "6-K", "2026-11-11T12:01:00.000Z", filed="2026-11-11"),
    _filing("0001513845-26-000010", "20-F", "2026-04-30T20:30:00.000Z", filed="2026-04-30"),
]


class FakeSec:
    """Routes SEC URLs to canned JSON and records every request."""

    def __init__(self) -> None:
        self.routes: dict[str, object] = {
            "/files/company_tickers_exchange.json": TICKER_MAP,
            f"/submissions/CIK{NVDA_CIK}.json": _submissions("NVIDIA CORP", ["NVDA"], NVDA_FILINGS),
            f"/submissions/CIK{NBIS_CIK}.json": _submissions("Nebius Group N.V.", ["NBIS"], NBIS_FILINGS),
            # The raw XML of NVDA_FILINGS' Form 4: a sale, so low.
            "/Archives/edgar/data/1045810/000104581026000099/form4.xml": httpx.Response(
                200, content=form4(NVDA_CIK, transaction("S", "1000", "180.5", ad="D"))
            ),
            "/submissions/CIK0009999999.json": _submissions(
                "Example Fund Trust",
                ["ANT"],
                [_filing("0009999999-26-000001", "485BPOS", "2026-10-01T13:00:00.000Z", filed="2026-10-01")],
                entity_type="other",
            ),
        }
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = self.routes.get(request.url.path)
        if body is None:
            return httpx.Response(404)
        if isinstance(body, httpx.Response):
            return body
        return httpx.Response(200, json=body)

    def client(self) -> SecClient:
        return SecClient(UA, transport=httpx.MockTransport(self.handler), pacer=Pacer(0), base_delay=0)

    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]


# --- client ----------------------------------------------------------------------------------------


def test_user_agent_is_required_and_must_name_a_contact(monkeypatch) -> None:
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    with pytest.raises(SecConfigurationError, match="SEC_USER_AGENT is not set"):
        user_agent_from_env()
    monkeypatch.setenv("SEC_USER_AGENT", "SentinelStream")
    with pytest.raises(SecConfigurationError, match="e-mail"):
        user_agent_from_env()
    monkeypatch.setenv("SEC_USER_AGENT", UA)
    assert user_agent_from_env() == UA


def test_client_sends_the_user_agent_and_retries_sec_throttling() -> None:
    fake = FakeSec()
    answers = iter([httpx.Response(403, headers={"Retry-After": "0"}), httpx.Response(200, json=TICKER_MAP)])

    def handler(request: httpx.Request) -> httpx.Response:
        fake.requests.append(request)
        return next(answers)

    with SecClient(UA, transport=httpx.MockTransport(handler), pacer=Pacer(0), base_delay=0) as client:
        rows = client.ticker_map()
    assert rows[0] == {"cik": 1045810, "name": "NVIDIA CORP", "ticker": "NVDA", "exchange": "Nasdaq"}
    assert [r.headers["User-Agent"] for r in fake.requests] == [UA, UA]


def test_client_errors_are_clear() -> None:
    with FakeSec().client() as client:
        with pytest.raises(SecError, match="404"):
            client.submissions("0000000001")
        with pytest.raises(ValueError, match="10 digits"):
            client.submissions("1045810")


# --- normalisation ---------------------------------------------------------------------------------


def test_archive_file_fetches_from_the_filing_folder_and_rejects_odd_names() -> None:
    fake = FakeSec()
    client = fake.client()

    body = client.archive_file(NVDA_CIK, "0001045810-26-000099", "form4.xml")

    assert b"<ownershipDocument>" in body
    assert str(fake.requests[-1].url) == (
        "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000099/form4.xml"
    )
    assert fake.requests[-1].headers["User-Agent"] == UA
    for name in ("../form4.xml", "a/b.xml", ""):
        with pytest.raises(ValueError):
            client.archive_file(NVDA_CIK, "0001045810-26-000099", name)
    with pytest.raises(ValueError):
        client.archive_file(NVDA_CIK, "000104581026000099", "form4.xml")
    with pytest.raises(SecError, match="404"):
        client.archive_file(NVDA_CIK, "0001045810-26-000098", "form4.xml")


def test_acceptance_time_z_is_utc() -> None:
    # EDGAR's index page shows this AMZN Form 4 as accepted 2026-11-24 18:46:00 (Eastern).
    accepted = parse_acceptance("2026-11-24T23:46:00.000Z")
    assert accepted == datetime(2026, 11, 24, 23, 46, tzinfo=UTC)
    assert accepted.astimezone(NEW_YORK) == datetime(2026, 11, 24, 18, 46, tzinfo=NEW_YORK)
    # Summer time: 20:30 UTC is 16:30 EDT.
    assert parse_acceptance("2026-04-30T20:30:00.000Z").astimezone(NEW_YORK).hour == 16
    # An explicit offset is taken as written; no zone at all means Eastern, as EDGAR's pages show.
    assert parse_acceptance("2026-11-19T16:05:12-05:00") == datetime(2026, 11, 19, 21, 5, 12, tzinfo=UTC)
    assert parse_acceptance("2026-11-19T16:05:12") == datetime(2026, 11, 19, 16, 5, 12, tzinfo=NEW_YORK)


def test_outside_edgar_hours() -> None:
    assert not outside_edgar_hours(parse_acceptance("2026-11-24T23:46:00.000Z"))  # 18:46 ET
    assert not outside_edgar_hours(parse_acceptance("2026-11-24T11:00:00.000Z"))  # 06:00 ET
    assert not outside_edgar_hours(parse_acceptance("2026-11-25T03:00:00.000Z"))  # 22:00 ET
    # The same digits read as Eastern, the old mistake, land outside 06:00-22:00 ET.
    assert outside_edgar_hours(datetime(2026, 11, 24, 23, 46, tzinfo=NEW_YORK))
    assert outside_edgar_hours(datetime(2026, 11, 24, 2, 7, tzinfo=NEW_YORK))


def test_normalise_keeps_valid_rows_and_counts_invalid_ones() -> None:
    bad = _filing("not-an-accession", "8-K", "2026-11-19T21:05:12.000Z", filed="2026-11-19")
    no_time = _filing("0001045810-26-000102", "8-K", "", filed="2026-11-19")
    records, invalid = normalise_recent_filings(
        NVDA_CIK, _submissions("NVIDIA CORP", ["NVDA"], [*NVDA_FILINGS, bad, no_time])
    )

    assert invalid == 2
    assert [r.accession_no for r in records] == [f["accessionNumber"] for f in NVDA_FILINGS]
    eight_k = records[0]
    assert (eight_k.form_type, eight_k.items, eight_k.filed_date, eight_k.report_date) == (
        "8-K",
        ["2.02", "9.01"],
        date(2026, 11, 19),
        None,
    )
    assert eight_k.is_xbrl and eight_k.cik == NVDA_CIK


def test_normalise_rejects_ragged_columns() -> None:
    submissions = _submissions("NVIDIA CORP", ["NVDA"], NVDA_FILINGS)
    submissions["filings"]["recent"]["form"].pop()
    with pytest.raises(SecError, match="different lengths"):
        normalise_recent_filings(NVDA_CIK, submissions)


# --- identity --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("forms", "expected"),
    [
        (["4", "8-K", "10-Q", "10-K"], "domestic"),
        (["6-K", "20-F/A", "6-K"], "foreign_private"),
        # An issuer that moved from 20-F to 10-K reporting is domestic now.
        (["8-K", "10-K", "6-K", "20-F"], "domestic"),
        (["6-K", "424B4", "F-1"], "foreign_private"),
        (["S-1/A", "S-1"], "domestic"),
        # A fresh IPO: the S-1 has dropped out of view behind insider filings.
        (["4", "4", "424B4", "FWP", "S-8", "EFFECT", "3"], "domestic"),
        (["SC 13G"], None),
    ],
)
def test_detect_filer_type(forms: list[str], expected: str | None) -> None:
    assert detect_filer_type({"filings": {"recent": {"form": forms}}}) == expected


def test_resolve_issuer_confirms_against_submissions() -> None:
    fake = FakeSec()
    with fake.client() as client:
        rows = client.ticker_map()
        issuer, submissions, raw = resolve_issuer("NBIS", rows, client)
        assert (issuer.cik, issuer.name, issuer.exchange, issuer.filer_type) == (
            NBIS_CIK,
            "Nebius Group N.V.",
            "Nasdaq",
            "foreign_private",
        )
        assert submissions["name"] == "Nebius Group N.V."
        assert raw.url == f"https://data.sec.gov/submissions/CIK{NBIS_CIK}.json" and b"Nebius" in raw.body
        with pytest.raises(IdentityError, match="not in SEC's ticker map"):
            resolve_issuer("SPCX", rows, client)
        with pytest.raises(IdentityError, match="files as a fund"):
            resolve_issuer("ANT", rows, client)


def test_a_new_issuer_labelled_other_resolves() -> None:
    # Shaped like a company that listed days ago: SEC labels it entityType "other" (fictional CIK).
    fake = FakeSec()
    forms = [("4", "2026-11-23"), ("424B4", "2026-11-19"), ("S-8", "2026-11-19"), ("3", "2026-11-18")]
    filings = [
        _filing(f"0001234568-26-00000{n}", form, f"{day}T17:00:00.000Z", filed=day)
        for n, (form, day) in enumerate(forms)
    ]
    fake.routes["/submissions/CIK0001234568.json"] = _submissions(
        "Example Software, PBC", ["EXSW"], filings, entity_type="other"
    )
    rows = [{"cik": 1234568, "name": "Example Software, PBC", "ticker": "EXSW", "exchange": "Nasdaq"}]
    with fake.client() as client:
        issuer, _, _ = resolve_issuer("EXSW", rows, client)
    assert (issuer.cik, issuer.filer_type) == ("0001234568", "domestic")


# --- handler against Postgres ----------------------------------------------------------------------


def _run(conn, *, tickers: list[str] | None = None, force_refresh: bool = False, run_mode: str = "manual") -> TaskRun:
    run_id = enqueue_run(
        conn,
        "ingest_sec_filings",
        trigger_source="test",
        run_mode=run_mode,
        requested_by="pytest",
        tickers=tickers,
        force_refresh=force_refresh,
    )
    conn.commit()
    return TaskRun(
        run_id, "ingest_sec_filings", "t", "test", run_mode, "pytest", tickers or [], None, force_refresh, {}
    )


# What onboarding records for the two issuers the fake SEC knows (ingestion.onboarding).
WATCHED = {
    "NVDA": (NVDA_CIK, "NVIDIA CORP", "domestic"),
    "NBIS": (NBIS_CIK, "Nebius Group N.V.", "foreign_private"),
}


def _watch(conn, *symbols: str, status: str = "backfilling") -> None:
    """Put seeded tickers in the poller's watch set, as onboarding would."""
    with conn.cursor() as cursor:
        for symbol in symbols or tuple(WATCHED):
            cik, name, filer_type = WATCHED[symbol]
            cursor.execute(
                "UPDATE instruments SET cik = %s, name = %s, filer_type = %s, onboarding_status = %s "
                "WHERE symbol = %s",
                (cik, name, filer_type, status, symbol),
            )
    conn.commit()


def _instrument(conn, symbol: str) -> tuple:
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT cik, name, exchange, filer_type, onboarding_status, onboarding_error FROM instruments "
            "WHERE symbol = %s",
            (symbol,),
        )
        row = cursor.fetchone()
    conn.rollback()
    return row


def _filings(conn) -> list[tuple]:
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT accession_no, cik, form_type, items, known_at, accepted_at, is_backfill, task_run_id "
            "FROM filings ORDER BY accession_no"
        )
        rows = cursor.fetchall()
    conn.rollback()
    return rows


def test_first_poll_records_history_as_backfill(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn)
    fake = FakeSec()
    run = _run(conn)

    result = ingest_sec_filings(run, conn, sec=fake.client())

    assert result.status == "succeeded"
    assert (result.fetched_count, result.inserted_count, result.deduped_count) == (5, 5, 0)
    rows = _filings(conn)
    assert len(rows) == 5
    assert all(row[6] is True and row[7] == run.id for row in rows)
    eight_k = next(row for row in rows if row[0] == "0001045810-26-000101")
    assert eight_k[2:4] == ("8-K", ["2.02", "9.01"])
    assert eight_k[4] == eight_k[5] == datetime(2026, 11, 19, 21, 5, 12, tzinfo=UTC)

    # Onboarding owns identity: the poller never reads the ticker map, and reads each issuer once.
    assert "/files/company_tickers_exchange.json" not in fake.paths()
    assert fake.paths().count(f"/submissions/CIK{NVDA_CIK}.json") == 1


def test_only_tickers_onboarding_has_identified_are_polled(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn, "NBIS", status="ready")
    with conn.cursor() as cursor:
        # NVDA has an identity but was removed from the watchlist; the rest have none yet.
        cursor.execute(
            "UPDATE instruments SET cik = %s, filer_type = 'domestic', onboarding_status = 'ready', active = FALSE "
            "WHERE symbol = 'NVDA'",
            (NVDA_CIK,),
        )
    conn.commit()
    fake = FakeSec()

    result = ingest_sec_filings(_run(conn), conn, sec=fake.client())

    assert set(result.meta["issuers"]) == {NBIS_CIK}
    assert fake.paths() == [f"/submissions/CIK{NBIS_CIK}.json"]


def test_later_polls_add_only_new_filings(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn)
    fake = FakeSec()
    ingest_sec_filings(_run(conn), conn, sec=fake.client())
    fake.requests.clear()

    new_8k = _filing("0001045810-26-000102", "8-K", "2026-11-24T13:00:00.000Z", filed="2026-11-24", items="5.02")
    fake.routes[f"/submissions/CIK{NVDA_CIK}.json"] = _submissions("NVIDIA CORP", ["NVDA"], [new_8k, *NVDA_FILINGS])
    second = _run(conn)
    result = ingest_sec_filings(second, conn, sec=fake.client())

    assert result.status == "succeeded"
    assert result.error_message is None
    assert (result.fetched_count, result.inserted_count, result.deduped_count) == (6, 1, 5)

    rows = {row[0]: row for row in _filings(conn)}
    assert rows["0001045810-26-000102"][6:] == (False, second.id)
    assert rows["0001045810-26-000101"][7] != second.id  # first sighting is kept


def _links(conn) -> dict[tuple[str, str], tuple[bool, int | None]]:
    with conn.cursor() as cursor:
        cursor.execute("SELECT accession_no, cik, is_backfill, task_run_id FROM filing_issuers")
        rows = {(row[0], row[1]): (row[2], row[3]) for row in cursor.fetchall()}
    conn.rollback()
    return rows


# A filing that EDGAR lists under both NVDA and NBIS, as an agreement between them might be.
SHARED = _filing("0001045810-26-000200", "8-K", "2026-11-25T13:00:00.000Z", filed="2026-11-25", items="1.01")


def _list_shared(fake: FakeSec, *, nvda: bool = True, nbis: bool = True) -> None:
    if nvda:
        fake.routes[f"/submissions/CIK{NVDA_CIK}.json"] = _submissions("NVIDIA CORP", ["NVDA"], [SHARED, *NVDA_FILINGS])
    if nbis:
        fake.routes[f"/submissions/CIK{NBIS_CIK}.json"] = _submissions(
            "Nebius Group N.V.", ["NBIS"], [SHARED, *NBIS_FILINGS]
        )


def test_every_poll_links_filings_to_the_issuer_that_lists_them(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn)
    fake = FakeSec()
    first = _run(conn)
    result = ingest_sec_filings(first, conn, sec=fake.client())

    assert result.meta["issuers"][NVDA_CIK]["linked"] == 3
    links = _links(conn)
    assert len(links) == 5
    assert links[("0001045810-26-000101", NVDA_CIK)] == (True, first.id)
    assert links[("0001513845-26-000040", NBIS_CIK)] == (True, first.id)

    # A rerun adds nothing.
    again = ingest_sec_filings(_run(conn), conn, sec=fake.client())
    assert again.meta["issuers"][NVDA_CIK]["linked"] == 0
    assert _links(conn) == links


def test_a_new_filing_listed_under_two_watched_issuers_is_news_for_both(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn)
    fake = FakeSec()
    ingest_sec_filings(_run(conn), conn, sec=fake.client())
    _list_shared(fake)

    second = _run(conn)
    result = ingest_sec_filings(second, conn, sec=fake.client())

    assert result.inserted_count == 1  # one filing row
    links = _links(conn)
    assert links[(SHARED["accessionNumber"], NVDA_CIK)] == (False, second.id)
    assert links[(SHARED["accessionNumber"], NBIS_CIK)] == (False, second.id)
    # The filing row keeps the issuer polled first.
    assert next(row for row in _filings(conn) if row[0] == SHARED["accessionNumber"])[1] == NVDA_CIK


def test_history_for_a_new_issuer_is_still_news_for_one_already_watched(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn)
    fake = FakeSec()
    ingest_sec_filings(_run(conn, tickers=["NBIS"]), conn, sec=fake.client())
    _list_shared(fake)

    # NVDA's first poll runs before NBIS's (lower CIK), so it stores the shared filing as history.
    second = _run(conn)
    ingest_sec_filings(second, conn, sec=fake.client())

    links = _links(conn)
    assert links[(SHARED["accessionNumber"], NVDA_CIK)] == (True, second.id)
    assert links[(SHARED["accessionNumber"], NBIS_CIK)] == (False, second.id)


def _events(conn) -> dict[tuple[str, str], tuple[bool, int | None]]:
    """Each event by (accession number, ticker), checking it copies its link and filing as ADR 0029 says."""
    with conn.cursor() as cursor:
        cursor.execute("""
            SELECT e.payload_ref, e.ticker, e.is_backfill, e.task_run_id,
                   (e.source, e.event_type, e.link_confidence) = ('sec', 'sec_filing', 1.00)
                   AND e.published_at = f.accepted_at AND e.known_at = f.accepted_at
                   AND e.first_seen_at = l.first_seen_at AND e.is_backfill = l.is_backfill
            FROM events e
            JOIN filings f ON f.accession_no = e.payload_ref
            JOIN instruments i ON i.symbol = e.ticker
            JOIN filing_issuers l ON l.accession_no = e.payload_ref AND l.cik = i.cik
            """)
        rows = cursor.fetchall()
        cursor.execute("SELECT count(*) FROM events")
        total = cursor.fetchone()[0]
    conn.rollback()
    assert total == len(rows) and all(row[4] for row in rows)
    return {(row[0], row[1]): (row[2], row[3]) for row in rows}


def test_each_link_gets_its_event_once(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn)
    fake = FakeSec()
    first = _run(conn)
    ingest_sec_filings(first, conn, sec=fake.client())
    _list_shared(fake)
    second = _run(conn)
    ingest_sec_filings(second, conn, sec=fake.client())

    # One event per link, under the watchlist ticker for its CIK, with the link's flag and run.
    tickers = {NVDA_CIK: "NVDA", NBIS_CIK: "NBIS"}
    expected = {(accession, tickers[cik]): link for (accession, cik), link in _links(conn).items()}
    events = _events(conn)
    assert events == expected and len(events) == 7
    assert events[(SHARED["accessionNumber"], "NBIS")] == (False, second.id)
    assert events[("0001045810-26-000101", "NVDA")] == (True, first.id)

    # A rerun adds nothing, and a link that lost its event gets it back on the next poll.
    with conn.cursor() as cursor:
        cursor.execute("DELETE FROM events WHERE payload_ref = %s AND ticker = 'NBIS'", (SHARED["accessionNumber"],))
    conn.commit()
    ingest_sec_filings(_run(conn), conn, sec=fake.client())
    assert _events(conn) == expected


def test_an_old_filing_found_under_a_second_issuer_is_linked_as_history(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn)
    fake = FakeSec()
    _list_shared(fake, nbis=False)
    ingest_sec_filings(_run(conn), conn, sec=fake.client())
    ingest_sec_filings(_run(conn), conn, sec=fake.client())  # NVDA's shared filing is now old news
    _list_shared(fake, nvda=False)

    third = _run(conn)
    result = ingest_sec_filings(third, conn, sec=fake.client())

    assert result.inserted_count == 0
    assert result.meta["issuers"][NBIS_CIK]["linked"] == 1
    assert _links(conn)[(SHARED["accessionNumber"], NBIS_CIK)] == (True, third.id)


def test_an_unreachable_sec_fails_the_run_without_marking_instruments(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn)
    fake = FakeSec()
    fake.routes[f"/submissions/CIK{NVDA_CIK}.json"] = httpx.Response(503)
    fake.routes[f"/submissions/CIK{NBIS_CIK}.json"] = httpx.Response(503)

    result = ingest_sec_filings(_run(conn, tickers=["NVDA", "NBIS"]), conn, sec=fake.client())

    assert result.status == "failed"
    assert "HTTP 503" in result.error_message
    assert _instrument(conn, "NVDA")[4:] == ("backfilling", None)


def test_backfill_runs_mark_filings_as_backfill_and_missing_user_agent_fails_clearly(
    connect_app_db, monkeypatch
) -> None:
    conn = connect_app_db()
    _watch(conn)
    fake = FakeSec()
    ingest_sec_filings(_run(conn, tickers=["NVDA"]), conn, sec=fake.client())
    newer = _filing("0001045810-26-000103", "8-K", "2026-11-24T14:00:00.000Z", filed="2026-11-24")
    fake.routes[f"/submissions/CIK{NVDA_CIK}.json"] = _submissions("NVIDIA CORP", ["NVDA"], [newer, *NVDA_FILINGS])

    ingest_sec_filings(_run(conn, tickers=["NVDA"], run_mode="backfill"), conn, sec=fake.client())
    assert {row[0]: row[6] for row in _filings(conn)}["0001045810-26-000103"] is True

    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    with pytest.raises(SecConfigurationError):
        ingest_sec_filings(_run(conn, tickers=["NVDA"]), conn)


def test_acceptance_times_in_the_future_are_flagged(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn)
    fake = FakeSec()
    later = (datetime.now(UTC) + timedelta(hours=2)).replace(tzinfo=None).isoformat(timespec="seconds") + ".000Z"
    future = _filing("0001045810-26-000104", "8-K", later, filed=date.today().isoformat())
    fake.routes[f"/submissions/CIK{NVDA_CIK}.json"] = _submissions("NVIDIA CORP", ["NVDA"], [future])

    result = ingest_sec_filings(_run(conn, tickers=["NVDA"]), conn, sec=fake.client())
    assert result.meta["future_acceptance"] == 1


def test_acceptance_times_outside_edgar_hours_are_flagged(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn)
    fake = FakeSec()
    in_hours = _filing("0001045810-26-000105", "8-K", "2026-11-24T21:05:00.000Z", filed="2026-11-24")  # 16:05 ET
    late = _filing("0001045810-26-000106", "4", "2026-11-25T04:30:00.000Z", filed="2026-11-24")  # 23:30 ET
    # SEC issues EFFECT notices in its own overnight batch, so 00:15 ET is expected for them.
    effect = _filing("9999999995-26-000107", "EFFECT", "2026-11-25T05:15:00.000Z", filed="2026-11-25")
    fake.routes[f"/submissions/CIK{NVDA_CIK}.json"] = _submissions("NVIDIA CORP", ["NVDA"], [in_hours, late, effect])

    result = ingest_sec_filings(_run(conn, tickers=["NVDA"]), conn, sec=fake.client())

    assert result.meta["acceptance_outside_edgar_hours"] == 1
    assert result.meta["issuers"][NVDA_CIK]["new"] == 3  # flagged, not dropped
    assert "future_acceptance" not in result.meta


def _raw_items(conn) -> list[tuple[str, str, str, str]]:
    with conn.cursor() as cursor:
        cursor.execute("SELECT source, kind, subject, url FROM raw_items ORDER BY id")
        rows = cursor.fetchall()
    conn.rollback()
    return rows


def test_the_poll_keeps_submissions_when_they_change_and_every_form4_xml(connect_app_db) -> None:
    conn = connect_app_db()
    _watch(conn)
    fake = FakeSec()
    first = _run(conn)
    ingest_sec_filings(first, conn, sec=fake.client())

    assert _raw_items(conn) == [
        ("sec", "submissions", NVDA_CIK, f"https://data.sec.gov/submissions/CIK{NVDA_CIK}.json"),
        ("sec", "submissions", NBIS_CIK, f"https://data.sec.gov/submissions/CIK{NBIS_CIK}.json"),
        (
            "sec",
            "form4",
            "0001045810-26-000099",
            "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000099/form4.xml",
        ),
    ]
    with conn.cursor() as cursor:
        cursor.execute("SELECT body, task_run_id FROM raw_items WHERE kind = 'form4'")
        body, run_id = cursor.fetchone()
    conn.rollback()
    assert (
        gzip.decompress(bytes(body)) == fake.routes["/Archives/edgar/data/1045810/000104581026000099/form4.xml"].content
    )
    assert run_id == first.id

    # Unchanged submissions are not kept again; NVDA's new filing changes its record, so it is.
    ingest_sec_filings(_run(conn), conn, sec=fake.client())
    assert len(_raw_items(conn)) == 3
    _list_shared(fake, nbis=False)
    ingest_sec_filings(_run(conn), conn, sec=fake.client())
    assert _raw_items(conn)[3:] == [
        ("sec", "submissions", NVDA_CIK, f"https://data.sec.gov/submissions/CIK{NVDA_CIK}.json")
    ]
