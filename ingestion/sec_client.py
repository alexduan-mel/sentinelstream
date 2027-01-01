"""SEC EDGAR client: declared User-Agent, client-side rate limit, retries with backoff.

Carried over from the prototype's ``company_context/sec_client.py``. Changes:

* Settings come from ``SEC_USER_AGENT`` only, and a missing or e-mail-less value fails the job.
* The response cache is gone. It kept non-Archive responses for an hour, which would hide new
  filings from the poller. Each run fetches the ticker map at most once, so nothing needs caching.
* Retries use the shared ``ingestion.http`` helpers. SEC answers a rate-limit breach with 403, so 403
  is retried too.

SEC's fair-access policy allows 10 requests a second. Every client in every process takes its tokens
from the ``sec`` bucket shared through Postgres (ADR 0019), which allows 10 in any second and averages
5, so the limit holds however many clients and processes call SEC.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

import httpx

from ingestion.http import RETRY_STATUSES, Limiter, send_with_retries
from ingestion.rate_buckets import shared_bucket
from ingestion.raw import RawResponse

TICKER_MAP_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
SUBMISSIONS_PAGE_URL = "https://data.sec.gov/submissions/{name}"
COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{folder}/{name}"
FULL_INDEX_URL = "https://www.sec.gov/Archives/edgar/full-index/{year}/QTR{quarter}/form.idx"
INSIDER_DATASETS_URL = "https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets"
MAX_RESPONSE_BYTES = 20_000_000
MAX_DATASET_BYTES = 200_000_000
TIMEOUT = httpx.Timeout(20.0, connect=5.0)

_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_CIK = re.compile(r"^[0-9]{10}$")
_ACCESSION = re.compile(r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$")
_ARCHIVE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")
# A dataset link on the index page: a path on www.sec.gov ending in e.g. 2025q3_form345.zip.
_DATASET_LINK = re.compile(r'href="(/files/[A-Za-z0-9/_.-]*?/(\d{4}q[1-4])_form345\.zip)"')
_SUBMISSIONS_PAGE = re.compile(r"^CIK[0-9]{10}-submissions-[0-9]{3}\.json$")


class SecConfigurationError(RuntimeError):
    pass


class SecError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class SecNotFoundError(SecError):
    """SEC answered 404: the document does not exist."""


def user_agent_from_env() -> str:
    """``SEC_USER_AGENT``, which SEC requires to name the application and a contact e-mail."""
    value = os.getenv("SEC_USER_AGENT", "").strip()
    if not value:
        raise SecConfigurationError(
            "SEC_USER_AGENT is not set; SEC requires an application name and contact e-mail, "
            "e.g. 'SentinelStream you@example.com'"
        )
    if not _EMAIL.search(value):
        raise SecConfigurationError("SEC_USER_AGENT must include a contact e-mail address")
    return value


class SecClient:
    def __init__(
        self,
        user_agent: str,
        *,
        transport: httpx.BaseTransport | None = None,
        pacer: Limiter | None = None,
        base_delay: float = 1.0,
    ) -> None:
        self._pacer = pacer or shared_bucket("sec")
        self._base_delay = base_delay
        self._http = httpx.Client(
            headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
            timeout=TIMEOUT,
            follow_redirects=False,
            transport=transport,
        )

    @classmethod
    def from_env(cls) -> SecClient:
        return cls(user_agent_from_env())

    def __enter__(self) -> SecClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def get_json(self, url: str) -> Any:
        return self._json(self._get_raw(url))

    def _get_raw(self, url: str) -> RawResponse:
        """The response body as received, for jobs that keep it (ADR 0030)."""
        return RawResponse.from_httpx(self._get(url))

    @staticmethod
    def _json(raw: RawResponse) -> Any:
        try:
            return json.loads(raw.body)
        except ValueError as exc:
            raise SecError(f"SEC response for {raw.url} is not JSON") from exc

    def _get(self, url: str, *, max_bytes: int = MAX_RESPONSE_BYTES) -> httpx.Response:
        response = send_with_retries(
            lambda: self._http.get(url),
            pacer=self._pacer,
            base_delay=self._base_delay,
            retry_statuses=RETRY_STATUSES | {403},
            describe=f"sec {httpx.URL(url).path}",
        )
        if response.status_code == 404:
            raise SecNotFoundError(f"SEC returned 404 for {url}", status_code=404)
        if not 200 <= response.status_code < 300:
            hint = " (check SEC_USER_AGENT and SEC fair-access limits)" if response.status_code in (403, 429) else ""
            raise SecError(
                f"SEC request failed: HTTP {response.status_code} for {url}{hint}", status_code=response.status_code
            )
        if len(response.content) > max_bytes:
            raise SecError(f"SEC response for {url} exceeds {max_bytes} bytes")
        return response

    def archive_file(self, cik: str, accession_no: str, name: str) -> bytes:
        """One file from a filing's EDGAR Archives folder, for example a Form 4's ownership XML."""
        return self.archive_file_raw(cik, accession_no, name).body

    def archive_file_raw(self, cik: str, accession_no: str, name: str) -> RawResponse:
        """:meth:`archive_file`, with where and when it was fetched."""
        if not _CIK.match(cik):
            raise ValueError(f"CIK must be 10 digits, got {cik!r}")
        if not _ACCESSION.match(accession_no):
            raise ValueError(f"not an accession number: {accession_no!r}")
        if not _ARCHIVE_NAME.match(name) or ".." in name:
            raise ValueError(f"not a plain file name: {name!r}")
        url = ARCHIVE_URL.format(cik=int(cik), folder=accession_no.replace("-", ""), name=name)
        return self._get_raw(url)

    def full_index(self, year: int, quarter: int) -> str:
        """EDGAR's full index of one quarter's filings by form type (``form.idx``, about 50 MB).

        Fixed-width text, one filing per line: form type, company name, CIK, date filed, file name.
        A quarter's file appears only after its first filing day; until then SEC answers 403, as it does
        for any missing file under ``/Archives``.
        """
        if not 1993 <= year <= 2100 or quarter not in (1, 2, 3, 4):
            raise ValueError(f"not an EDGAR quarter: {year} Q{quarter}")
        return self._get(FULL_INDEX_URL.format(year=year, quarter=quarter), max_bytes=MAX_DATASET_BYTES).text

    def insider_dataset_links(self) -> dict[str, str]:
        """Quarter (``2025q3``) -> URL of each Insider Transactions Data Set listed on SEC's index page.

        Links are read from the page because SEC keeps the files in more than one folder.
        """
        page = self._get(INSIDER_DATASETS_URL).text
        links = {quarter: f"https://www.sec.gov{path}" for path, quarter in _DATASET_LINK.findall(page)}
        if not links:
            raise SecError("SEC insider datasets page lists no datasets; its layout may have changed")
        return links

    def insider_dataset(self, url: str) -> httpx.Response:
        """One quarter's Insider Transactions Data Set (a ZIP of tab-separated files)."""
        parsed = httpx.URL(url)
        if parsed.host != "www.sec.gov" or ".." in parsed.path or not _DATASET_LINK.match(f'href="{parsed.path}"'):
            raise ValueError(f"not an SEC insider dataset URL: {url!r}")
        return self._get(url, max_bytes=MAX_DATASET_BYTES)

    def ticker_map(self) -> list[dict[str, Any]]:
        """SEC's ticker → CIK map, one dict per row (``cik``, ``name``, ``ticker``, ``exchange``)."""
        payload = self.get_json(TICKER_MAP_URL)
        try:
            fields = payload["fields"]
            return [dict(zip(fields, row, strict=True)) for row in payload["data"]]
        except (KeyError, TypeError, ValueError) as exc:
            raise SecError("SEC ticker map has an unexpected shape") from exc

    def submissions(self, cik: str) -> dict[str, Any]:
        """The issuer's submissions record: identity plus its most recent filings (up to ~1,000)."""
        return self.submissions_raw(cik)[0]

    def submissions_raw(self, cik: str) -> tuple[dict[str, Any], RawResponse]:
        """:meth:`submissions`, with the response as received."""
        if not _CIK.match(cik):
            raise ValueError(f"CIK must be 10 digits, got {cik!r}")
        raw = self._get_raw(SUBMISSIONS_URL.format(cik=cik))
        payload = self._json(raw)
        if not isinstance(payload, dict):
            raise SecError(f"SEC submissions for CIK {cik} has an unexpected shape")
        return payload, raw

    def submissions_page(self, name: str) -> dict[str, Any]:
        """An older page of an issuer's filings, named in ``filings.files`` of its submissions record.

        A page holds the same columns as the record's ``recent`` block, at its top level.
        """
        return self.submissions_page_raw(name)[0]

    def submissions_page_raw(self, name: str) -> tuple[dict[str, Any], RawResponse]:
        """:meth:`submissions_page`, with the response as received."""
        if not _SUBMISSIONS_PAGE.match(name):
            raise ValueError(f"not a submissions page name: {name!r}")
        raw = self._get_raw(SUBMISSIONS_PAGE_URL.format(name=name))
        payload = self._json(raw)
        if not isinstance(payload, dict):
            raise SecError(f"SEC submissions page {name} has an unexpected shape")
        return payload, raw

    def company_facts(self, cik: str) -> dict[str, Any] | None:
        """Every XBRL fact the issuer has filed, by taxonomy and concept; None if it has filed none."""
        return self.company_facts_raw(cik)[0]

    def company_facts_raw(self, cik: str) -> tuple[dict[str, Any] | None, RawResponse | None]:
        """:meth:`company_facts`, with the response as received (None with the payload)."""
        if not _CIK.match(cik):
            raise ValueError(f"CIK must be 10 digits, got {cik!r}")
        url = COMPANY_FACTS_URL.format(cik=cik)
        try:
            raw = self._get_raw(url)
        except SecNotFoundError:
            return None, None  # a company that has not filed XBRL yet, such as a recent IPO
        payload = self._json(raw)
        if not isinstance(payload, dict):
            raise SecError(f"SEC company facts for CIK {cik} have an unexpected shape")
        return payload, raw
