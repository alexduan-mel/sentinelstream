"""Finnhub client: company news (ADR 0032).

Carried over from the prototype's ``ingestion/finnhub_client.py``. Changes:

* Retries and pacing use the shared ``ingestion.http`` helpers and the ``finnhub`` bucket shared by
  every process through Postgres (ADR 0019), not the prototype's own loop.
* The key goes in the ``X-Finnhub-Token`` header, never in the URL, so URLs can be logged and kept
  with the raw response (ADR 0030) as they are.
* A missing key fails the job with a clear error (ground rule 5).

``company-news`` returns at most about 250 articles per request, newest first, for whole dates.
"""

from __future__ import annotations

import json
import os
from datetime import date
from typing import Any

import httpx

from ingestion.http import Limiter, send_with_retries
from ingestion.rate_buckets import shared_bucket
from ingestion.raw import RawResponse

BASE_URL = "https://finnhub.io/api/v1"
TIMEOUT = httpx.Timeout(20.0, connect=5.0)
MAX_RESPONSE_BYTES = 10_000_000


class FinnhubConfigurationError(RuntimeError):
    pass


class FinnhubError(RuntimeError):
    pass


def api_key_from_env() -> str:
    value = os.getenv("FINNHUB_API_KEY", "").strip()
    if not value:
        raise FinnhubConfigurationError("FINNHUB_API_KEY is not set; news ingestion needs a Finnhub API key")
    return value


class FinnhubClient:
    def __init__(
        self,
        api_key: str,
        *,
        transport: httpx.BaseTransport | None = None,
        pacer: Limiter | None = None,
        base_delay: float = 1.0,
    ) -> None:
        self._api_key = api_key
        self._pacer = pacer or shared_bucket("finnhub")
        self._base_delay = base_delay
        self._http = httpx.Client(
            base_url=BASE_URL,
            headers={"X-Finnhub-Token": api_key},
            timeout=TIMEOUT,
            follow_redirects=False,
            transport=transport,
        )

    @classmethod
    def from_env(cls) -> FinnhubClient:
        return cls(api_key_from_env())

    def __enter__(self) -> FinnhubClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def _redact(self, text: str) -> str:
        return text.replace(self._api_key, "[redacted]")

    def company_news_raw(self, symbol: str, date_from: date, date_to: date) -> tuple[list[dict[str, Any]], RawResponse]:
        """Articles Finnhub lists for ``symbol`` dated ``date_from``..``date_to``, newest first.

        Returns the parsed list and the response as received (ADR 0030).
        """
        what = f"company news {symbol} {date_from.isoformat()}..{date_to.isoformat()}"
        params = {"symbol": symbol, "from": date_from.isoformat(), "to": date_to.isoformat()}
        try:
            response = send_with_retries(
                lambda: self._http.get("/company-news", params=params),
                pacer=self._pacer,
                base_delay=self._base_delay,
                describe=f"finnhub {what}",
            )
        except httpx.TransportError as exc:
            raise FinnhubError(f"Finnhub request for {what} failed: {self._redact(str(exc))}") from None

        if response.status_code >= 400:
            body = self._redact(response.text.strip())[:300]
            hint = " Check FINNHUB_API_KEY." if response.status_code in (401, 403) else ""
            raise FinnhubError(f"Finnhub request for {what} failed: HTTP {response.status_code} {body}{hint}")
        if len(response.content) > MAX_RESPONSE_BYTES:
            raise FinnhubError(f"Finnhub response for {what} exceeds {MAX_RESPONSE_BYTES} bytes")
        try:
            payload = json.loads(response.content)
        except ValueError as exc:
            raise FinnhubError(f"Finnhub response for {what} is not JSON") from exc
        if not isinstance(payload, list):
            raise FinnhubError(f"Finnhub response for {what} is not a list of articles")
        return payload, RawResponse.from_httpx(response)
