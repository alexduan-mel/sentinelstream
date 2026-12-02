"""Raw payloads kept unchanged (ADR 0030): the Postgres buffer and the hourly archive to S3."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
from datetime import UTC, datetime

import pytest

from ingestion.raw import RawResponse, buffer_raw
from ingestion.raw_archive import RawArchiveConfigurationError, archive_raw_payloads
from orchestration.task_runs import TaskRun

BUCKET = "sentinelstream-data-test"
NVDA_CIK = "0001045810"
FORM4 = "0001045810-26-000099"


class KeyTaken(Exception):
    """What botocore raises for a conditional put on an existing key."""

    def __init__(self) -> None:
        super().__init__("At least one of the pre-conditions you specified did not hold")
        self.response = {"Error": {"Code": "PreconditionFailed"}}


class FakeS3:
    """Objects by key; honours If-None-Match like S3, and can be told to fail."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.puts: list[dict] = []
        self.down = False

    def put_object(self, **kwargs) -> dict:
        if self.down:
            raise ConnectionError("S3 unreachable")
        assert kwargs["Bucket"] == BUCKET and kwargs["IfNoneMatch"] == "*"
        self.puts.append(kwargs)
        if kwargs["Key"] in self.objects:
            raise KeyTaken()
        self.objects[kwargs["Key"]] = kwargs["Body"]
        return {}

    def get_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803 (boto3's names)
        return {"Body": io.BytesIO(self.objects[Key])}

    def lines(self, key: str) -> list[dict]:
        return [json.loads(line) for line in gzip.decompress(self.objects[key]).decode().splitlines()]


def _response(body: bytes, *, at: str, url: str = "https://www.sec.gov/x", content_type: str = "application/json"):
    return RawResponse(url=url, body=body, content_type=content_type, fetched_at=datetime.fromisoformat(at))


def _buffer(conn, body: bytes, *, kind: str = "submissions", subject: str = NVDA_CIK, at: str, **kwargs) -> int | None:
    added = buffer_raw(
        conn, _response(body, at=at), source="sec", kind=kind, subject=subject, task_run_id=None, **kwargs
    )
    conn.commit()
    return added


def _run() -> TaskRun:
    return TaskRun(1, "archive_raw_payloads", "t", "test", "manual", "pytest", [], None, False, {})


def _items(conn) -> list[tuple]:
    with conn.cursor() as cursor:
        cursor.execute("SELECT kind, subject, s3_key, body IS NULL, bytes FROM raw_items ORDER BY id")
        rows = cursor.fetchall()
    conn.rollback()
    return rows


def test_a_response_is_buffered_gzipped_with_its_hash(connect_app_db) -> None:
    conn = connect_app_db()
    assert _buffer(conn, b'{"name": "NVIDIA"}', at="2026-12-01T15:04:05+00:00")
    with conn.cursor() as cursor:
        cursor.execute("SELECT source, kind, subject, url, content_type, sha256, bytes, body FROM raw_items")
        source, kind, subject, url, content_type, sha256, size, body = cursor.fetchone()
    assert (source, kind, subject, url, content_type, size) == (
        "sec",
        "submissions",
        NVDA_CIK,
        "https://www.sec.gov/x",
        "application/json",
        18,
    )
    assert gzip.decompress(bytes(body)) == b'{"name": "NVIDIA"}'
    assert sha256 == hashlib.sha256(b'{"name": "NVIDIA"}').hexdigest()


def test_only_if_changed_skips_a_copy_identical_to_the_latest(connect_app_db) -> None:
    conn = connect_app_db()
    assert _buffer(conn, b"v1", at="2026-12-01T15:00:00+00:00", only_if_changed=True)
    assert not _buffer(conn, b"v1", at="2026-12-01T15:05:00+00:00", only_if_changed=True)
    assert _buffer(conn, b"v2", at="2026-12-01T15:10:00+00:00", only_if_changed=True)
    # Back to v1: it differs from the latest copy, so it is kept again.
    assert _buffer(conn, b"v1", at="2026-12-01T15:15:00+00:00", only_if_changed=True)
    # Another subject has its own history, and without the flag every copy is kept.
    assert _buffer(conn, b"v1", subject="0001513845", at="2026-12-01T15:15:00+00:00", only_if_changed=True)
    assert _buffer(conn, b"v1", at="2026-12-01T15:20:00+00:00")
    assert len(_items(conn)) == 5


def test_archive_writes_one_object_per_source_kind_and_hour(connect_app_db) -> None:
    conn = connect_app_db()
    _buffer(conn, b'{"a": "caf\xc3\xa9"}', at="2026-12-01T15:04:05.123456+00:00")
    _buffer(conn, b"\xff\xfe binary", at="2026-12-01T15:59:59+00:00")
    _buffer(conn, b"<xml/>", kind="form4", subject=FORM4, at="2026-12-01T15:30:00+00:00")
    _buffer(conn, b"{}", at="2026-12-01T16:00:00+00:00")
    s3 = FakeS3()

    result = archive_raw_payloads(_run(), conn, s3=s3, bucket=BUCKET)

    assert result.status == "succeeded" and result.inserted_count == 4
    assert sorted(s3.objects) == [
        "raw/sec/form4/2026-12-01/15-0.jsonl.gz",
        "raw/sec/submissions/2026-12-01/15-0.jsonl.gz",
        "raw/sec/submissions/2026-12-01/16-0.jsonl.gz",
    ]
    first, second = s3.lines("raw/sec/submissions/2026-12-01/15-0.jsonl.gz")
    # Text stays text, bytes that aren't UTF-8 are base64, and both hash back to the original.
    assert first == {
        "sha256": first["sha256"],
        "fetched_at": "2026-12-01T15:04:05.123456+00:00",
        "url": "https://www.sec.gov/x",
        "subject": NVDA_CIK,
        "content_type": "application/json",
        "body": '{"a": "café"}',
    }
    assert second["body_b64"] == "//4gYmluYXJ5" and "body" not in second
    # Each row now has its key and no body.
    assert [(kind, key, gone) for kind, _subject, key, gone, _bytes in _items(conn)] == [
        ("submissions", "raw/sec/submissions/2026-12-01/15-0.jsonl.gz", True),
        ("submissions", "raw/sec/submissions/2026-12-01/15-0.jsonl.gz", True),
        ("form4", "raw/sec/form4/2026-12-01/15-0.jsonl.gz", True),
        ("submissions", "raw/sec/submissions/2026-12-01/16-0.jsonl.gz", True),
    ]
    # Nothing left: a rerun uploads nothing.
    assert archive_raw_payloads(_run(), conn, s3=s3, bucket=BUCKET).meta == {"message": "nothing_pending"}
    assert len(s3.puts) == 3


def test_a_late_row_for_an_archived_hour_goes_into_the_next_part(connect_app_db) -> None:
    conn = connect_app_db()
    s3 = FakeS3()
    _buffer(conn, b"first", at="2026-12-01T15:10:00+00:00")
    archive_raw_payloads(_run(), conn, s3=s3, bucket=BUCKET)
    _buffer(conn, b"late", at="2026-12-01T15:20:00+00:00")

    archive_raw_payloads(_run(), conn, s3=s3, bucket=BUCKET)

    assert [line["body"] for line in s3.lines("raw/sec/submissions/2026-12-01/15-0.jsonl.gz")] == ["first"]
    assert [line["body"] for line in s3.lines("raw/sec/submissions/2026-12-01/15-1.jsonl.gz")] == ["late"]


def test_a_rerun_after_a_crash_marks_rows_the_object_already_holds(connect_app_db) -> None:
    conn = connect_app_db()
    _buffer(conn, b"one", at="2026-12-01T15:10:00+00:00")
    _buffer(conn, b"two", at="2026-12-01T15:20:00+00:00")
    s3 = FakeS3()
    archive_raw_payloads(_run(), conn, s3=s3, bucket=BUCKET)
    uploaded = dict(s3.objects)
    # As if the run had crashed after the upload and before its commit, and a row arrived since.
    with conn.cursor() as cursor:
        cursor.execute("SELECT id FROM raw_items ORDER BY id")
        for (row_id,), body in zip(cursor.fetchall(), (b"one", b"two"), strict=True):
            cursor.execute(
                "UPDATE raw_items SET s3_key = NULL, body = %s WHERE id = %s", (gzip.compress(body, mtime=0), row_id)
            )
    conn.commit()
    _buffer(conn, b"three", at="2026-12-01T15:30:00+00:00")

    result = archive_raw_payloads(_run(), conn, s3=s3, bucket=BUCKET)

    assert result.status == "succeeded"
    key = "raw/sec/submissions/2026-12-01/15-0.jsonl.gz"
    assert s3.objects[key] == uploaded[key]
    assert [line["body"] for line in s3.lines("raw/sec/submissions/2026-12-01/15-1.jsonl.gz")] == ["three"]
    assert [key for _k, _s, key, _g, _b in _items(conn)] == [
        "raw/sec/submissions/2026-12-01/15-0.jsonl.gz",
        "raw/sec/submissions/2026-12-01/15-0.jsonl.gz",
        "raw/sec/submissions/2026-12-01/15-1.jsonl.gz",
    ]


def test_an_object_with_unknown_items_is_kept_and_the_run_fails(connect_app_db) -> None:
    conn = connect_app_db()
    s3 = FakeS3()
    s3.objects["raw/sec/submissions/2026-12-01/15-0.jsonl.gz"] = gzip.compress(
        b'{"sha256": "' + b"0" * 64 + b'", "subject": "x", "fetched_at": "2026-12-01T15:00:00.000000+00:00"}\n'
    )
    before = dict(s3.objects)
    _buffer(conn, b"mine", at="2026-12-01T15:10:00+00:00")

    result = archive_raw_payloads(_run(), conn, s3=s3, bucket=BUCKET)

    # Never overwritten; the pending row still reaches S3, in the next part, and the alarm fires.
    assert result.status == "failed" and "not pending" in result.error_message
    key = "raw/sec/submissions/2026-12-01/15-0.jsonl.gz"
    assert s3.objects[key] == before[key]
    assert _items(conn)[0][2] == "raw/sec/submissions/2026-12-01/15-1.jsonl.gz"


def test_an_s3_outage_leaves_rows_buffered_and_fails_the_run(connect_app_db) -> None:
    conn = connect_app_db()
    _buffer(conn, b"kept", at="2026-12-01T15:10:00+00:00")
    s3 = FakeS3()
    s3.down = True

    result = archive_raw_payloads(_run(), conn, s3=s3, bucket=BUCKET)

    assert result.status == "failed" and "S3 unreachable" in result.error_message
    assert _items(conn)[0][2:4] == (None, False)
    s3.down = False
    assert archive_raw_payloads(_run(), conn, s3=s3, bucket=BUCKET).status == "succeeded"


def test_a_form4_filing_points_at_its_archived_xml(connect_app_db) -> None:
    conn = connect_app_db()
    with conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO filings (accession_no, cik, form_type, filed_date, accepted_at, known_at) "
            "VALUES (%s, %s, '4', '2026-12-01', '2026-12-01 15:00+00', '2026-12-01 15:00+00')",
            (FORM4, NVDA_CIK),
        )
    conn.commit()
    _buffer(conn, b"<ownershipDocument/>", kind="form4", subject=FORM4, at="2026-12-01T15:10:00+00:00")
    _buffer(conn, b"<ownershipDocument/> again", kind="form4", subject=FORM4, at="2026-12-01T17:10:00+00:00")

    archive_raw_payloads(_run(), conn, s3=FakeS3(), bucket=BUCKET)

    with conn.cursor() as cursor:
        cursor.execute("SELECT raw_s3_key, raw_sha256 FROM filings WHERE accession_no = %s", (FORM4,))
        key, sha256 = cursor.fetchone()
        cursor.execute("SELECT sha256 FROM raw_items ORDER BY id LIMIT 1")
        first = cursor.fetchone()[0]
    assert (key, sha256) == ("raw/sec/form4/2026-12-01/15-0.jsonl.gz", first)  # the first copy wins


def test_without_data_bucket_the_archive_fails_clearly(connect_app_db, monkeypatch) -> None:
    monkeypatch.delenv("DATA_BUCKET", raising=False)
    with pytest.raises(RawArchiveConfigurationError, match="DATA_BUCKET is not set"):
        archive_raw_payloads(_run(), connect_app_db(), s3=FakeS3())


def test_raw_response_keeps_the_body_and_an_overriding_url() -> None:
    import httpx

    request = httpx.Request("GET", "https://api.massive.com/v2/x?apiKey=secret")
    response = httpx.Response(200, content=b'{"ok": 1}', headers={"content-type": "application/json"}, request=request)
    raw = RawResponse.from_httpx(response, url="https://api.massive.com/v2/x")
    assert (raw.url, raw.body, raw.content_type) == ("https://api.massive.com/v2/x", b'{"ok": 1}', "application/json")
    assert raw.fetched_at.tzinfo is UTC
