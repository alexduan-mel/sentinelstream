"""Provider rate limits shared by every process through Postgres (ADR 0019).

Each provider has one token bucket, a row in ``rate_buckets``. Before every request (retries
included) a process takes a token in one ``UPDATE``. The row lock means two processes never spend
the same token, and the database clock means they all agree on the time. When no token is left, the
process sleeps until one has grown back, or until ``blocked_until``, then tries again.

``SharedBucket`` keeps the ``Pacer`` interface (``wait`` and ``hold_off``), so the provider clients
and ``send_with_retries`` only change which limiter they are given. A ``hold_off`` (a backoff or a
``Retry-After``) moves ``blocked_until``, which holds off every process, not only this one.

Each process takes tokens on its own autocommit connection, opened on first use, never on a job's
connection: a long job's open transaction must never hold a bucket's row.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

import psycopg2
from psycopg2.extensions import connection as Connection

LOGGER = logging.getLogger(__name__)

# Never sleep less than this between tries, so a stale estimate can't spin.
MIN_SLEEP_SECONDS = 0.001

# The tokens the bucket holds now: what was left at updated_at plus what has grown back since,
# capped at capacity. The fraction is kept, so a busy bucket still reaches a whole token.
_AVAILABLE = (
    "LEAST(capacity, tokens + EXTRACT(EPOCH FROM clock_timestamp() - updated_at)::double precision"
    " * refill_per_second)"
)

# Take one token if a whole one is there and the bucket is not blocked. Otherwise, how long to wait:
# until blocked_until, or until one token has grown back. When a token was taken the wait is unused.
_TAKE = f"""
WITH taken AS (
  UPDATE rate_buckets
  SET tokens = {_AVAILABLE} - 1,
      updated_at = clock_timestamp()
  WHERE name = %(name)s
    AND clock_timestamp() >= blocked_until
    AND {_AVAILABLE} >= 1
  RETURNING 1
)
SELECT EXISTS (SELECT 1 FROM taken),
       GREATEST(
         EXTRACT(EPOCH FROM blocked_until - clock_timestamp())::double precision,
         (1 - {_AVAILABLE}) / refill_per_second,
         0
       )
FROM rate_buckets
WHERE name = %(name)s
"""

_HOLD_OFF = """
UPDATE rate_buckets
SET blocked_until = GREATEST(blocked_until, clock_timestamp() + make_interval(secs => %(seconds)s))
WHERE name = %(name)s
RETURNING 1
"""


class RateBucketError(RuntimeError):
    pass


def _connect_default() -> Connection:
    from orchestration import db

    return db.connect(application_name="sentinelstream-rate")


class SharedBucket:
    """One provider's token bucket in ``rate_buckets``, shared by every process."""

    def __init__(
        self,
        name: str,
        *,
        connect: Callable[[], Connection] = _connect_default,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.name = name
        self._connect = connect
        self._sleep = sleep
        self._lock = threading.Lock()
        self._conn: Connection | None = None

    def wait(self) -> None:
        """Block until a token is free, then take it."""
        while True:
            taken, wait_seconds = self._fetch(_TAKE, {"name": self.name})
            if taken:
                return
            self._sleep(max(MIN_SLEEP_SECONDS, wait_seconds))

    def hold_off(self, seconds: float) -> None:
        """No request from any process for at least ``seconds`` (backoff, ``Retry-After``)."""
        self._fetch(_HOLD_OFF, {"name": self.name, "seconds": max(0.0, float(seconds))})

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _fetch(self, query: str, params: dict[str, object]) -> tuple:
        with self._lock:
            if self._conn is None or self._conn.closed:
                self._conn = self._connect()
                self._conn.autocommit = True
            try:
                with self._conn.cursor() as cursor:
                    cursor.execute(query, params)
                    row = cursor.fetchone()
            except (psycopg2.OperationalError, psycopg2.InterfaceError):
                # A broken connection is dropped; the next request opens a new one.
                self._conn.close()
                self._conn = None
                raise
        if row is None:
            raise RateBucketError(f"rate bucket {self.name!r} is missing from rate_buckets; run the migrations")
        return row


_BUCKETS: dict[str, SharedBucket] = {}
_BUCKETS_LOCK = threading.Lock()


def shared_bucket(name: str) -> SharedBucket:
    """This process's handle on the bucket ``name``, with its own connection, opened on first use."""
    with _BUCKETS_LOCK:
        bucket = _BUCKETS.get(name)
        if bucket is None:
            bucket = _BUCKETS[name] = SharedBucket(name)
        return bucket
