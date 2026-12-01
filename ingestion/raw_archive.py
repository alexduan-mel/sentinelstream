"""``archive_raw_payloads``: move buffered raw responses from Postgres to S3 each hour (ADR 0030).

Rows of ``raw_items`` not archived yet are grouped by source, kind and the UTC hour they were
fetched. Each group becomes one gzipped JSON Lines object, one line per response:

    raw/{source}/{kind}/{YYYY-MM-DD}/{HH}-{part}.jsonl.gz

Each line holds ``sha256``, ``fetched_at``, ``url``, ``subject``, ``content_type`` and ``body`` (text,
when the bytes are valid UTF-8) or ``body_b64``. The rows then get their key and lose their body.

Objects are never overwritten. A row committed after its hour was archived goes into the next part,
and every upload is conditional (``If-None-Match: *``). If S3 refuses because the key exists, the
object is read back: rows it already holds (a rerun after a crash between upload and commit) are
marked archived with it, and the rest go into the next part. An object holding items that aren't
pending is not expected, so the run still archives the rest but ends failed, which raises the
``task_run_failed`` alarm.

A Form 4's filing gets the key and hash of its XML (``filings.raw_s3_key`` and ``raw_sha256``).
"""

from __future__ import annotations

import base64
import gzip
import io
import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg2.extensions import connection as Connection

from orchestration.task_runs import RunResult, TaskRun

LOGGER = logging.getLogger(__name__)

TASK_ID = "archive_raw_payloads"
PREFIX = "raw"


class RawArchiveConfigurationError(RuntimeError):
    pass


def bucket_from_env() -> str:
    """``DATA_BUCKET``: the stage-1 data bucket's name, from Terraform's ``data_bucket`` output."""
    value = os.getenv("DATA_BUCKET", "").strip()
    if not value:
        raise RawArchiveConfigurationError(
            "DATA_BUCKET is not set; archiving raw payloads needs the S3 data bucket's name "
            "(Terraform output data_bucket, Parameter Store /sentinelstream/DATA_BUCKET)"
        )
    return value


def s3_client() -> Any:
    import boto3  # imported here so the API and other jobs don't pay for it

    return boto3.client("s3", region_name=os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or None)


@dataclass(frozen=True)
class _Group:
    source: str
    kind: str
    hour: datetime  # UTC, on the hour

    @property
    def prefix(self) -> str:
        return f"{PREFIX}/{self.source}/{self.kind}/{self.hour:%Y-%m-%d}/{self.hour:%H}-"


@dataclass(frozen=True)
class _Item:
    id: int
    sha256: str
    fetched_at: datetime
    url: str
    subject: str
    content_type: str | None
    body: bytes  # as received, not gzipped

    @property
    def identity(self) -> tuple[str, str, str]:
        return self.sha256, self.subject, _timestamp(self.fetched_at)

    def line(self) -> dict[str, Any]:
        line: dict[str, Any] = {
            "sha256": self.sha256,
            "fetched_at": _timestamp(self.fetched_at),
            "url": self.url,
            "subject": self.subject,
            "content_type": self.content_type,
        }
        try:
            line["body"] = self.body.decode("utf-8")
        except UnicodeDecodeError:
            line["body_b64"] = base64.b64encode(self.body).decode("ascii")
        return line


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def encode_object(items: list[_Item]) -> bytes:
    text = "".join(json.dumps(item.line(), ensure_ascii=False, sort_keys=True) + "\n" for item in items)
    return gzip.compress(text.encode("utf-8"), mtime=0)


def decode_identities(data: bytes) -> set[tuple[str, str, str]]:
    """The (sha256, subject, fetched_at) of each line of an archived object."""
    identities = set()
    with gzip.open(io.BytesIO(data), "rt", encoding="utf-8") as lines:
        for raw_line in lines:
            if raw_line.strip():
                line = json.loads(raw_line)
                identities.add((line["sha256"], line["subject"], line["fetched_at"]))
    return identities


def _pending_groups(conn: Connection) -> list[_Group]:
    with conn.cursor() as cursor:
        cursor.execute("""
            SELECT DISTINCT source, kind, date_trunc('hour', fetched_at AT TIME ZONE 'UTC') AS hour
            FROM raw_items
            WHERE s3_key IS NULL
            ORDER BY hour, source, kind
            """)
        groups = [_Group(source, kind, hour.replace(tzinfo=UTC)) for source, kind, hour in cursor.fetchall()]
    conn.commit()
    return groups


def _pending_items(conn: Connection, group: _Group) -> list[_Item]:
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT id, sha256, fetched_at, url, subject, content_type, body
            FROM raw_items
            WHERE s3_key IS NULL AND source = %s AND kind = %s AND fetched_at >= %s AND fetched_at < %s
            ORDER BY id
            """,
            (group.source, group.kind, group.hour, group.hour + timedelta(hours=1)),
        )
        return [
            _Item(row[0], row[1], row[2], row[3], row[4], row[5], gzip.decompress(bytes(row[6])))
            for row in cursor.fetchall()
        ]


def _next_part(conn: Connection, group: _Group) -> int:
    """One past the highest part recorded for the group's hour (0 if none)."""
    with conn.cursor() as cursor:
        cursor.execute(
            """
            SELECT max(substring(s3_key FROM '-([0-9]+)\\.jsonl\\.gz$')::int)
            FROM raw_items
            WHERE source = %s AND kind = %s AND s3_key LIKE %s
            """,
            (group.source, group.kind, group.prefix + "%"),
        )
        highest = cursor.fetchone()[0]
    return 0 if highest is None else highest + 1


def _mark_archived(conn: Connection, ids: list[int], key: str) -> None:
    with conn.cursor() as cursor:
        cursor.execute("UPDATE raw_items SET s3_key = %s, body = NULL WHERE id = ANY(%s)", (key, ids))
        # Lineage: a Form 4's filing points at its XML; the first copy archived wins.
        cursor.execute(
            """
            UPDATE filings f
            SET raw_s3_key = r.s3_key, raw_sha256 = r.sha256
            FROM raw_items r
            WHERE r.id = ANY(%s) AND r.source = 'sec' AND r.kind = 'form4'
              AND f.accession_no = r.subject AND f.raw_s3_key IS NULL
            """,
            (ids,),
        )


def _is_key_taken(exc: Exception) -> bool:
    """S3's answer to a conditional put on a key that exists (412), or to a racing one (409)."""
    error = getattr(exc, "response", {}).get("Error", {})
    return str(error.get("Code")) in ("PreconditionFailed", "ConditionalRequestConflict", "412", "409")


def _archive_group(conn: Connection, s3: Any, bucket: str, group: _Group, meta: dict[str, Any]) -> int:
    """Upload the group's pending rows and mark them archived; returns how many were archived."""
    items = _pending_items(conn, group)
    archived = 0
    part = _next_part(conn, group)
    while items:
        key = f"{group.prefix}{part}.jsonl.gz"
        try:
            s3.put_object(
                Bucket=bucket,
                Key=key,
                Body=encode_object(items),
                ContentType="application/x-ndjson",
                ContentEncoding="gzip",
                IfNoneMatch="*",
            )
        except Exception as exc:
            if not _is_key_taken(exc):
                raise
            held = decode_identities(s3.get_object(Bucket=bucket, Key=key)["Body"].read())
            already = [item for item in items if item.identity in held]
            if len(already) < len(held):
                meta["errors"].append(f"{key} already holds {len(held) - len(already)} item(s) that are not pending")
                LOGGER.error("raw_archive_unexpected_object key=%s", key)
            if already:
                _mark_archived(conn, [item.id for item in already], key)
                conn.commit()
                archived += len(already)
            items = [item for item in items if item.identity not in held]
            part += 1
            continue
        _mark_archived(conn, [item.id for item in items], key)
        conn.commit()
        meta["objects"].append(key)
        archived += len(items)
        items = []
    return archived


def archive_raw_payloads(run: TaskRun, conn: Connection, *, s3: Any = None, bucket: str | None = None) -> RunResult:
    bucket = bucket or bucket_from_env()
    groups = _pending_groups(conn)
    if not groups:
        return RunResult(status="succeeded", meta={"message": "nothing_pending"})
    client = s3 if s3 is not None else s3_client()
    meta: dict[str, Any] = {"objects": [], "errors": []}
    archived = 0
    try:
        for group in groups:
            archived += _archive_group(conn, client, bucket, group, meta)
    except Exception as exc:
        # S3 unreachable or refusing: what is left stays buffered for the next run.
        conn.rollback()
        meta["errors"].append(f"{type(exc).__name__}: {exc}")
        LOGGER.warning("raw_archive_failed run_id=%d error=%s", run.id, exc)
    LOGGER.info("raw_archive_done objects=%d items=%d", len(meta["objects"]), archived)
    return RunResult(
        status="failed" if meta["errors"] else "succeeded",
        fetched_count=archived,
        inserted_count=archived,
        error_message="; ".join(meta["errors"]) or None,
        meta=meta,
    )
