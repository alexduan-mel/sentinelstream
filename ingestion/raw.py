"""Raw payloads kept unchanged (ADR 0030): the buffer side.

A job that parses a response into stored facts calls :func:`buffer_raw` before writing those facts,
and commits both together, so a fact never exists without the bytes it came from. The job never
talks to S3: ``archive_raw_payloads`` (``ingestion.raw_archive``) moves the buffered rows there each
hour, so an S3 outage can't hold up an alert.

Unchanged means the body's bytes exactly as received, after HTTP transfer decoding, with their
SHA-256.
"""

from __future__ import annotations

import gzip
import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from psycopg2.extensions import connection as Connection


@dataclass(frozen=True)
class RawResponse:
    """One response body as received, with where and when it came from."""

    url: str
    body: bytes
    content_type: str | None
    fetched_at: datetime

    @classmethod
    def from_httpx(cls, response: httpx.Response, *, url: str | None = None) -> RawResponse:
        """``url`` overrides the request's, for a provider whose URL carries an API key."""
        return cls(
            url=url or str(response.request.url),
            body=response.content,
            content_type=response.headers.get("content-type"),
            fetched_at=datetime.now(UTC),
        )

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.body).hexdigest()


def buffer_raw(
    conn: Connection,
    response: RawResponse,
    *,
    source: str,
    kind: str,
    subject: str,
    task_run_id: int | None,
    only_if_changed: bool = False,
) -> int | None:
    """Add the response to ``raw_items`` without committing; the caller commits it with its facts.

    With ``only_if_changed``, nothing is added when the latest copy kept for the same source, kind
    and subject has the same hash (submissions and company facts, which are fetched far more often
    than they change). Returns the new row's id, so facts can point at it, or None if nothing was added.
    """
    sha256 = response.sha256
    with conn.cursor() as cursor:
        if only_if_changed:
            cursor.execute(
                """
                SELECT sha256 FROM raw_items
                WHERE source = %s AND kind = %s AND subject = %s
                ORDER BY fetched_at DESC, id DESC
                LIMIT 1
                """,
                (source, kind, subject),
            )
            latest = cursor.fetchone()
            if latest is not None and latest[0] == sha256:
                return None
        cursor.execute(
            """
            INSERT INTO raw_items (source, kind, subject, url, content_type, sha256, bytes, fetched_at, body,
                                   task_run_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                source,
                kind,
                subject,
                response.url,
                response.content_type,
                sha256,
                len(response.body),
                response.fetched_at,
                gzip.compress(response.body, mtime=0),
                task_run_id,
            ),
        )
        return int(cursor.fetchone()[0])
