from __future__ import annotations

import pytest

from api.filings import filing_items
from filings.edgar import sec_index_url
from filings.form_8k import ITEM_TITLES, item_title
from ingestion.events import record_sec_events

NVDA_CIK = "0001045810"
AMZN_CIK = "0001018724"
UNKNOWN_CIK = "0000000001"
EARNINGS_REASON = "Item 2.02 Results of Operations and Financial Condition"
PURCHASE_REASON = "2 open-market purchases by Jassy Andrew R (Director)"


def test_8k_items_have_sec_titles_and_other_forms_do_not() -> None:
    assert item_title("5.02").startswith("Departure of Directors or Certain Officers")
    assert item_title(" 2.02 ") == "Results of Operations and Financial Condition"
    assert item_title("9.99") is None
    assert all(len(number) == 4 and number[1] == "." for number in ITEM_TITLES)

    assert [item.model_dump() for item in filing_items("8-K/A", ["4.02", "9.99"])] == [
        {"number": "4.02", "title": ITEM_TITLES["4.02"]},
        {"number": "9.99", "title": None},
    ]
    assert [item.title for item in filing_items("1-U", ["1.01"])] == [None]


def test_sec_index_url_drops_cik_zeros_and_accession_dashes() -> None:
    assert sec_index_url(NVDA_CIK, "0001045810-26-000123") == (
        "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000123/0001045810-26-000123-index.htm"
    )


def _link(cursor, accession: str, cik: str) -> None:
    """Link a filing to an issuer, with its event, as the SEC poll does."""
    cursor.execute(
        "INSERT INTO filing_issuers (accession_no, cik, is_backfill) VALUES (%s, %s, FALSE)", (accession, cik)
    )
    record_sec_events(cursor, [(accession, cik)])


def _seed(connect_app_db) -> None:
    conn = connect_app_db()
    with conn.cursor() as cursor:
        cursor.execute("UPDATE instruments SET cik = %s WHERE symbol = 'NVDA'", (NVDA_CIK,))
        cursor.execute("UPDATE instruments SET cik = %s WHERE symbol = 'AMZN'", (AMZN_CIK,))
        # A second, inactive symbol on NVDA's CIK must not displace the watchlist ticker.
        cursor.execute(
            "INSERT INTO instruments (symbol, asset_type, role, cik, active) "
            "VALUES ('AAAA', 'equity', 'watchlist', %s, FALSE)",
            (NVDA_CIK,),
        )
        rows = [
            # accession, cik, form, items, accepted (UTC)
            ("0001045810-26-000001", NVDA_CIK, "8-K", ["2.02", "9.01"], "2026-11-20 21:05:00+00"),
            ("0001018724-26-000002", AMZN_CIK, "4", [], "2026-11-21 04:30:00+00"),  # Nov 20 23:30 ET
            ("0001018724-26-000003", AMZN_CIK, "10-Q", [], "2026-11-21 15:00:00+00"),
            # Filed by an agent for NVDA, and not classified yet.
            ("0000000001-26-000004", NVDA_CIK, "8-K", ["8.01"], "2026-11-22 13:00:00+00"),
        ]
        for accession, cik, form, items, accepted in rows:
            cursor.execute(
                """
                INSERT INTO filings (accession_no, cik, form_type, items, filed_date, accepted_at, known_at)
                VALUES (%s, %s, %s, %s, %s::timestamptz::date, %s, %s)
                """,
                (accession, cik, form, items, accepted, accepted, accepted),
            )
            _link(cursor, accession, cik)
        # NVDA's 8-K is also listed under AMZN, so it belongs to both.
        _link(cursor, "0001045810-26-000001", AMZN_CIK)
        # Materiality per link. The agent's 8-K stays unclassified.
        for accession, cik, level, reason in (
            ("0001045810-26-000001", NVDA_CIK, "high", EARNINGS_REASON),
            ("0001045810-26-000001", AMZN_CIK, "low", "8-K without a high item"),
            ("0001018724-26-000002", AMZN_CIK, "high", PURCHASE_REASON),
            ("0001018724-26-000003", AMZN_CIK, "low", "10-Q: not pushed in v0"),
        ):
            cursor.execute(
                "UPDATE filing_issuers SET materiality = %s, materiality_reason = %s, classified_at = NOW() "
                "WHERE accession_no = %s AND cik = %s",
                (level, reason, accession, cik),
            )
        # Two purchases count; the sale does not.
        for line, code, shares, disposed in ((1, "P", 1000, "A"), (2, "P", 400.5, "A"), (3, "S", 9999, "D")):
            cursor.execute(
                "INSERT INTO form4_transactions (accession_no, line_no, issuer_cik, reporting_owners, owner_roles, "
                "transaction_code, acquired_disposed, shares, known_at) "
                "VALUES ('0001018724-26-000002', %s, %s, 'Jassy Andrew R', 'Director', %s, %s, %s, "
                "'2026-11-21 04:30:00+00')",
                (line, AMZN_CIK, code, disposed, shares),
            )
        cursor.execute(
            "INSERT INTO alert_deliveries (accession_no, channel, status, attempts, delivered_at) "
            "VALUES ('0001018724-26-000002', 'slack', 'delivered', 1, '2026-11-21 04:34:10+00')"
        )
        cursor.execute(
            "INSERT INTO alert_deliveries (accession_no, channel, status, skip_reason) "
            "VALUES ('0001045810-26-000001', 'slack', 'skipped', %s)",
            ("classified before the Slack notifier was switched on",),
        )
    conn.commit()


def _accessions(page: dict) -> list[str]:
    return [item["accession_no"] for item in page["items"]]


def test_filings_need_a_session(api_client) -> None:
    assert api_client.get("/api/filings").status_code == 401
    assert api_client.get("/api/filings/facets").status_code == 401
    assert api_client.get("/api/filings/0001045810-26-000001").status_code == 401


def test_filings_are_listed_newest_first_with_ticker_items_and_link(signed_in_client, connect_app_db) -> None:
    _seed(connect_app_db)

    page = signed_in_client.get("/api/filings").json()

    assert page["total"] == 4
    assert _accessions(page) == [
        "0000000001-26-000004",
        "0001018724-26-000003",
        "0001018724-26-000002",
        "0001045810-26-000001",
    ]
    unclassified, _, form4, earnings = page["items"]
    assert unclassified["tickers"] == ["NVDA"]
    assert (unclassified["materiality"], unclassified["materiality_reason"], unclassified["slack"]) == (
        None,
        None,
        None,
    )
    assert form4["tickers"] == ["AMZN"] and form4["items"] == []
    assert (form4["materiality"], form4["materiality_reason"], form4["purchase_shares"]) == (
        "high",
        PURCHASE_REASON,
        1400.5,
    )
    assert form4["slack"] == {"status": "delivered", "delivered_at": "2026-11-21T04:34:10Z", "detail": None}
    assert earnings == {
        "accession_no": "0001045810-26-000001",
        "cik": NVDA_CIK,
        "tickers": ["AMZN", "NVDA"],
        "form_type": "8-K",
        "items": [
            {"number": "2.02", "title": "Results of Operations and Financial Condition"},
            {"number": "9.01", "title": "Financial Statements and Exhibits"},
        ],
        "accepted_at": "2026-11-20T21:05:00Z",
        "filed_date": "2026-11-20",
        "sec_url": sec_index_url(NVDA_CIK, "0001045810-26-000001"),
        # High for NVDA, low for AMZN: high wins, with NVDA's reason.
        "materiality": "high",
        "materiality_reason": EARNINGS_REASON,
        "purchase_shares": None,
        "slack": {
            "status": "skipped",
            "delivered_at": None,
            "detail": "classified before the Slack notifier was switched on",
        },
        # The items say what it is, so no description; news for both companies.
        "description": [],
        "history": False,
    }


def test_rows_without_items_say_what_the_filing_is(signed_in_client, connect_app_db) -> None:
    _seed(connect_app_db)
    conn = connect_app_db()
    with conn.cursor() as cursor:
        # A Form 4 whose XML is not read yet, and a form nobody has described.
        for accession, form in (("0001018724-26-000005", "4"), ("0001018724-26-000006", "1-U")):
            cursor.execute(
                "INSERT INTO filings (accession_no, cik, form_type, items, filed_date, accepted_at, known_at) "
                "VALUES (%s, %s, %s, '{}', '2026-11-19', '2026-11-19 15:00+00', '2026-11-19 15:00+00')",
                (accession, AMZN_CIK, form),
            )
            _link(cursor, accession, AMZN_CIK)
    conn.commit()

    by_accession = {f["accession_no"]: f for f in signed_in_client.get("/api/filings").json()["items"]}

    # Two purchases add up as one kind; the sale is the larger kind, so it comes first.
    assert by_accession["0001018724-26-000002"]["description"] == [
        "Sale 9,999 sh, open-market purchase 1,400.5 sh",
        "Jassy Andrew R · Director",
    ]
    assert by_accession["0001018724-26-000003"]["description"] == ["Quarterly report"]
    assert by_accession["0001018724-26-000005"]["description"] == ["An insider's report of a trade"]
    assert by_accession["0001018724-26-000006"]["description"] == []


def test_filings_filter_by_ticker_form_and_eastern_date(signed_in_client, connect_app_db) -> None:
    _seed(connect_app_db)

    def get(**params) -> dict:
        response = signed_in_client.get("/api/filings", params=params)
        assert response.status_code == 200, response.text
        return response.json()

    assert _accessions(get(ticker=["amzn"])) == [
        "0001018724-26-000003",
        "0001018724-26-000002",
        "0001045810-26-000001",  # linked to AMZN as well as NVDA
    ]
    assert _accessions(get(ticker=["NVDA"])) == ["0000000001-26-000004", "0001045810-26-000001"]
    assert get(ticker=["NVDA", "AMZN"])["total"] == 4
    assert get(ticker=["ZZZZ"]) == {"items": [], "total": 0}
    assert _accessions(get(form_type=["8-K", "4"])) == [
        "0000000001-26-000004",
        "0001018724-26-000002",
        "0001045810-26-000001",
    ]
    # 04:30 UTC on Nov 21 is 23:30 ET on Nov 20, so it belongs to Nov 20.
    assert _accessions(get(accepted_from="2026-11-20", accepted_to="2026-11-20")) == [
        "0001018724-26-000002",
        "0001045810-26-000001",
    ]
    assert _accessions(get(accepted_from="2026-11-21")) == ["0000000001-26-000004", "0001018724-26-000003"]

    assert _accessions(get(materiality="high")) == ["0001018724-26-000002", "0001045810-26-000001"]
    # Low means every link classified and none high, so the unclassified 8-K is in neither.
    assert _accessions(get(materiality="low")) == ["0001018724-26-000003"]
    assert get(materiality="high", ticker=["NVDA"])["total"] == 1

    paged = get(limit=1, offset=1)
    assert _accessions(paged) == ["0001018724-26-000003"] and paged["total"] == 4
    assert get(limit=10, offset=10) == {"items": [], "total": 4}


def test_date_filters_use_the_zone_the_page_shows(signed_in_client, connect_app_db) -> None:
    _seed(connect_app_db)

    # 04:30 UTC on Nov 21 is 15:30 AEDT on Nov 21 (but Nov 20 in ET); 21:05 UTC on Nov 20 is 08:05 on Nov 21.
    params = {"accepted_from": "2026-11-21", "accepted_to": "2026-11-21", "tz": "Australia/Melbourne"}
    page = signed_in_client.get("/api/filings", params=params)
    assert _accessions(page.json()) == ["0001018724-26-000002", "0001045810-26-000001"]


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 201},
        {"offset": -1},
        {"accepted_from": "nope"},
        {"accepted_from": "2026-11-22", "accepted_to": "2026-11-21"},
        {"materiality": "medium"},
        {"tz": "Mars/Olympus"},
    ],
)
def test_filings_reject_bad_parameters(signed_in_client, params) -> None:
    assert signed_in_client.get("/api/filings", params=params).status_code == 422


def test_facets_list_resolved_watchlist_tickers_and_stored_forms(signed_in_client, connect_app_db) -> None:
    assert signed_in_client.get("/api/filings/facets").json() == {"tickers": [], "form_types": []}

    _seed(connect_app_db)

    assert signed_in_client.get("/api/filings/facets").json() == {
        "tickers": ["AMZN", "NVDA"],
        "form_types": ["10-Q", "4", "8-K"],
    }


# --- one filing ------------------------------------------------------------------------------------


def _seen(connect_app_db, accession: str, first_seen: str) -> None:
    conn = connect_app_db()
    with conn.cursor() as cursor:
        cursor.execute("UPDATE filings SET first_seen_at = %s WHERE accession_no = %s", (first_seen, accession))
        cursor.execute("UPDATE filing_issuers SET first_seen_at = %s WHERE accession_no = %s", (first_seen, accession))
    conn.commit()


def test_a_pushed_form4_shows_its_delays_issuers_and_transactions(signed_in_client, connect_app_db) -> None:
    _seed(connect_app_db)
    _seen(connect_app_db, "0001018724-26-000002", "2026-11-21 04:33:00+00")  # accepted 04:30:00

    response = signed_in_client.get("/api/filings/0001018724-26-000002")

    assert response.status_code == 200
    detail = response.json()
    assert (detail["materiality"], detail["purchase_shares"], detail["tickers"]) == ("high", 1400.5, ["AMZN"])
    assert detail["detection_delay_seconds"] == 180.0
    assert detail["alert_latency_seconds"] == 250.0  # delivered 04:34:10
    assert detail["slack"]["status"] == "delivered" and detail["slack_attempts"] == 1
    assert detail["issuers"] == [
        {
            "ticker": "AMZN",
            "cik": AMZN_CIK,
            "materiality": "high",
            "materiality_reason": PURCHASE_REASON,
            "is_backfill": False,
            "first_seen_at": "2026-11-21T04:33:00Z",
        }
    ]
    lines = detail["form4_transactions"]
    assert [(t["line_no"], t["transaction_code"], t["acquired_disposed"], t["shares"]) for t in lines] == [
        (1, "P", "A", 1000.0),
        (2, "P", "A", 400.5),
        (3, "S", "D", 9999.0),
    ]
    assert lines[0]["reporting_owners"] == "Jassy Andrew R" and lines[0]["owner_roles"] == "Director"


def test_a_shared_8k_lists_each_issuer_and_why_it_was_not_pushed(signed_in_client, connect_app_db) -> None:
    _seed(connect_app_db)
    conn = connect_app_db()
    with conn.cursor() as cursor:
        cursor.execute(
            "UPDATE filings SET primary_document = 'nvda-8k.htm', report_date = '2026-11-20' "
            "WHERE accession_no = '0001045810-26-000001'"
        )
    conn.commit()

    detail = signed_in_client.get("/api/filings/0001045810-26-000001").json()

    assert [(i["ticker"], i["materiality"]) for i in detail["issuers"]] == [("AMZN", "low"), ("NVDA", "high")]
    assert detail["primary_document_url"] == (
        "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000001/nvda-8k.htm"
    )
    assert detail["report_date"] == "2026-11-20"
    assert detail["slack"]["status"] == "skipped"
    assert detail["alert_latency_seconds"] is None
    assert detail["form4_transactions"] == []


def test_history_has_no_detection_delay(signed_in_client, connect_app_db) -> None:
    _seed(connect_app_db)
    conn = connect_app_db()
    with conn.cursor() as cursor:
        cursor.execute("UPDATE filing_issuers SET is_backfill = TRUE WHERE accession_no = '0001018724-26-000003'")
    conn.commit()

    detail = signed_in_client.get("/api/filings/0001018724-26-000003").json()

    assert detail["detection_delay_seconds"] is None
    assert detail["issuers"][0]["is_backfill"] is True
    assert detail["history"] is True


def test_a_filing_is_history_only_when_every_company_loaded_it_as_history(signed_in_client, connect_app_db) -> None:
    _seed(connect_app_db)
    conn = connect_app_db()
    with conn.cursor() as cursor:
        # NVDA's 8-K is history for NVDA but news for AMZN.
        cursor.execute(
            "UPDATE filing_issuers SET is_backfill = TRUE WHERE accession_no = '0001045810-26-000001' AND cik = %s",
            (NVDA_CIK,),
        )
    conn.commit()

    by_accession = {f["accession_no"]: f for f in signed_in_client.get("/api/filings").json()["items"]}

    assert by_accession["0001045810-26-000001"]["history"] is False
    assert by_accession["0000000001-26-000004"]["history"] is False  # news for its only company


def test_a_filing_with_no_watchlist_ticker_is_not_listed_but_still_opens(signed_in_client, connect_app_db) -> None:
    # A link whose CIK has no instrument gets no event (ADR 0029), so the list, which reads events,
    # leaves the filing out. Its detail page still opens.
    conn = connect_app_db()
    with conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO filings (accession_no, cik, form_type, items, filed_date, accepted_at, known_at) "
            "VALUES ('0000000001-26-000009', %s, '8-K', '{8.01}', '2026-11-22', '2026-11-22 13:00+00', "
            "'2026-11-22 13:00+00')",
            (UNKNOWN_CIK,),
        )
        _link(cursor, "0000000001-26-000009", UNKNOWN_CIK)
        cursor.execute("SELECT count(*) FROM events")
        assert cursor.fetchone()[0] == 0
    conn.commit()

    assert signed_in_client.get("/api/filings").json() == {"items": [], "total": 0}
    detail = signed_in_client.get("/api/filings/0000000001-26-000009").json()
    assert [(i["ticker"], i["cik"]) for i in detail["issuers"]] == [(None, UNKNOWN_CIK)]


def test_an_unknown_or_malformed_accession_is_refused(signed_in_client) -> None:
    assert signed_in_client.get("/api/filings/0001045810-26-999999").status_code == 404
    assert signed_in_client.get("/api/filings/not-an-accession").status_code == 422
    assert signed_in_client.get("/api/filings/facets").status_code == 200  # still the facets route
