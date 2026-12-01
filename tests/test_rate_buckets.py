"""Provider rate limits shared through Postgres (ADR 0019), against a real database."""

from __future__ import annotations

import math
import threading
import time

import httpx
import psycopg2
import pytest

from ingestion import rate_buckets
from ingestion.http import send_with_retries
from ingestion.massive_client import MassiveClient
from ingestion.rate_buckets import RateBucketError, SharedBucket, shared_bucket
from ingestion.sec_client import SecClient


class RecordingSleep:
    """Really sleeps (the bucket runs on the database clock) and records each request."""

    def __init__(self) -> None:
        self.slept: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.slept.append(seconds)
        time.sleep(seconds)


def _set_bucket(conn, name: str, *, capacity: float, refill: float, tokens: float, age_seconds: float = 0) -> None:
    with conn.cursor() as cursor:
        cursor.execute(
            "INSERT INTO rate_buckets (name, capacity, refill_per_second, tokens, updated_at) "
            "VALUES (%s, %s, %s, %s, clock_timestamp() - make_interval(secs => %s)) "
            "ON CONFLICT (name) DO UPDATE SET capacity = EXCLUDED.capacity, "
            "refill_per_second = EXCLUDED.refill_per_second, tokens = EXCLUDED.tokens, "
            "updated_at = EXCLUDED.updated_at, blocked_until = 'epoch'",
            (name, capacity, refill, tokens, age_seconds),
        )
    conn.commit()


def _bucket(connect, name: str = "test", sleep=None) -> SharedBucket:
    return SharedBucket(name, connect=connect, sleep=sleep or RecordingSleep())


def _try_take(bucket: SharedBucket) -> tuple[bool, float]:
    return bucket._fetch(rate_buckets._TAKE, {"name": bucket.name})


# --- the bucket's arithmetic ------------------------------------------------------------------------


def test_takes_up_to_capacity_then_waits_for_the_refill(connect_app_db) -> None:
    _set_bucket(connect_app_db(), "test", capacity=3, refill=20, tokens=3)
    sleep = RecordingSleep()
    bucket = _bucket(connect_app_db, sleep=sleep)

    for _ in range(3):
        bucket.wait()
    assert sleep.slept == []

    bucket.wait()
    # The fourth waits about one refill interval (1/20 s), not longer.
    assert sleep.slept and sum(sleep.slept) <= 0.05 + 0.01


def test_refill_is_capped_at_capacity(connect_app_db) -> None:
    # Empty an hour ago: an hour of refill is far more than 2 tokens, but the bucket holds at most 2.
    _set_bucket(connect_app_db(), "test", capacity=2, refill=1, tokens=0, age_seconds=3600)
    bucket = _bucket(connect_app_db)

    assert _try_take(bucket)[0]
    assert _try_take(bucket)[0]
    taken, wait_seconds = _try_take(bucket)
    assert not taken
    assert 0.9 < wait_seconds <= 1.0


def test_fractions_are_kept_so_the_wait_is_only_the_rest(connect_app_db) -> None:
    _set_bucket(connect_app_db(), "test", capacity=1, refill=1, tokens=0.5)
    bucket = _bucket(connect_app_db)

    taken, wait_seconds = _try_take(bucket)

    assert not taken
    # Half a token is already earned, so only half a second is left.
    assert 0.4 < wait_seconds <= 0.5
    # A failed take changes nothing: the fraction is still there.
    with connect_app_db().cursor() as cursor:
        cursor.execute("SELECT tokens FROM rate_buckets WHERE name = 'test'")
        assert cursor.fetchone()[0] == 0.5


# --- shared across connections ------------------------------------------------------------------------


def test_two_processes_together_never_exceed_the_limit(connect_app_db) -> None:
    capacity, refill, per_thread = 2, 20, 15
    _set_bucket(connect_app_db(), "test", capacity=capacity, refill=refill, tokens=capacity)
    buckets = [_bucket(connect_app_db), _bucket(connect_app_db)]
    taken_at: list[float] = []
    lock = threading.Lock()

    def take_all(bucket: SharedBucket) -> None:
        for _ in range(per_thread):
            bucket.wait()
            with lock:
                taken_at.append(time.monotonic())

    started = time.monotonic()
    threads = [threading.Thread(target=take_all, args=(bucket,)) for bucket in buckets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert len(taken_at) == 2 * per_thread
    # Over any span from the start, the total taken never exceeds capacity + rate x span. Each
    # connection counted alone would finish in half the time.
    taken_at.sort()
    for count, moment in enumerate(taken_at, start=1):
        span = moment - started
        assert count <= capacity + refill * span + 1, (count, span)
    assert taken_at[-1] - started >= (2 * per_thread - capacity) / refill - 0.05


def test_hold_off_in_one_process_holds_off_the_others(connect_app_db) -> None:
    _set_bucket(connect_app_db(), "test", capacity=5, refill=5, tokens=5)
    sleep = RecordingSleep()
    told, other = _bucket(connect_app_db), _bucket(connect_app_db, sleep=sleep)

    told.hold_off(0.3)
    other.wait()

    assert 0.2 < sum(sleep.slept) < 0.4


def test_hold_off_never_shortens_a_longer_block(connect_app_db) -> None:
    _set_bucket(connect_app_db(), "test", capacity=5, refill=5, tokens=5)
    bucket = _bucket(connect_app_db)

    bucket.hold_off(30)
    bucket.hold_off(1)

    taken, wait_seconds = _try_take(bucket)
    assert not taken
    assert 29 < wait_seconds <= 30


def test_retry_after_reaches_every_process(connect_app_db) -> None:
    _set_bucket(connect_app_db(), "test", capacity=5, refill=5, tokens=5)
    other = _bucket(connect_app_db)
    seen_by_other: list[tuple[bool, float]] = []

    def told_sleep(seconds: float) -> None:
        # While the told process waits out the Retry-After, the other one may not send either.
        seen_by_other.append(_try_take(other))
        time.sleep(seconds)

    told = _bucket(connect_app_db, sleep=told_sleep)
    request = httpx.Request("GET", "https://x.test")
    responses = iter([httpx.Response(429, headers={"Retry-After": "0.3"}, request=request), httpx.Response(200)])

    assert send_with_retries(lambda: next(responses), pacer=told, base_delay=0).status_code == 200
    taken, wait_seconds = seen_by_other[0]
    assert not taken
    assert 0.2 < wait_seconds <= 0.3


# --- connections ------------------------------------------------------------------------------------


def test_takes_never_leave_the_row_locked(connect_app_db) -> None:
    _set_bucket(connect_app_db(), "test", capacity=5, refill=5, tokens=5)
    bucket = _bucket(connect_app_db)
    bucket.wait()

    other = connect_app_db()
    with other.cursor() as cursor:
        # Autocommit: the take's transaction is over, so the row is free at once.
        cursor.execute("SELECT 1 FROM rate_buckets WHERE name = 'test' FOR UPDATE NOWAIT")
    other.rollback()


def test_a_closed_connection_is_reopened(connect_app_db) -> None:
    _set_bucket(connect_app_db(), "test", capacity=5, refill=5, tokens=5)
    bucket = _bucket(connect_app_db)
    bucket.wait()
    bucket._conn.close()

    bucket.wait()


def test_a_broken_connection_fails_the_request_then_is_replaced(connect_app_db) -> None:
    _set_bucket(connect_app_db(), "test", capacity=5, refill=5, tokens=5)
    bucket = _bucket(connect_app_db)
    bucket.wait()
    killer = connect_app_db()
    killer.autocommit = True
    with killer.cursor() as cursor:
        cursor.execute("SELECT pg_terminate_backend(%s)", (bucket._conn.get_backend_pid(),))

    with pytest.raises((psycopg2.OperationalError, psycopg2.InterfaceError)):
        bucket.wait()
    bucket.wait()


def test_a_missing_bucket_fails_clearly(connect_app_db) -> None:
    with pytest.raises(RateBucketError, match="'nope' is missing"):
        _bucket(connect_app_db, "nope").wait()


# --- settings ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "most", "window_seconds"),
    # Provider limits: SEC 10 a second, Massive 5 a minute, Finnhub 60 a minute. Each bucket keeps a margin.
    [("sec", 7, 1), ("massive", 4, 60), ("finnhub", 50, 60)],
)
def test_seeded_buckets_stay_under_each_providers_limit(connect_app_db, name, most, window_seconds) -> None:
    with connect_app_db().cursor() as cursor:
        cursor.execute("SELECT capacity, refill_per_second, tokens FROM rate_buckets WHERE name = %s", (name,))
        capacity, refill, tokens = cursor.fetchone()
    # Whole requests in any window: at most capacity + refill x window.
    assert math.floor(capacity + refill * window_seconds + 1e-9) == most
    assert tokens == capacity


def test_clients_use_the_shared_buckets_by_default() -> None:
    transport = httpx.MockTransport(lambda _r: httpx.Response(200))
    with SecClient("SentinelStream test@example.com", transport=transport) as sec:
        assert sec._pacer is shared_bucket("sec")
    with MassiveClient("key", transport=transport) as massive:
        assert massive._pacer is shared_bucket("massive")
    assert shared_bucket("sec") is not shared_bucket("massive")


def test_default_run_sizes_end_before_the_next_run_is_due(connect_app_db) -> None:
    """Background runs may be long now (ADR 0019 step 3), but not so long that they pile up."""
    from ingestion import market_8k, market_bars

    conn = connect_app_db()
    with conn.cursor() as cursor:
        cursor.execute("SELECT name, capacity, refill_per_second FROM rate_buckets")
        buckets = {name: (capacity, refill) for name, capacity, refill in cursor.fetchall()}
        cursor.execute(
            "SELECT task_id, interval_minutes * 60 FROM task_definitions WHERE task_id IN (%s, %s)",
            (market_bars.TASK_ID, market_8k.TASK_ID),
        )
        interval_seconds = dict(cursor.fetchall())

    # Market-wide bars: one Massive request per day.
    capacity, refill = buckets["massive"]
    bars_seconds = (market_bars.DEFAULT_MAX_DAYS - capacity) / refill
    assert bars_seconds <= 0.75 * interval_seconds[market_bars.TASK_ID]

    # Market-wide 8-Ks: one index file, then at most two SEC requests a company (an older page).
    capacity, refill = buckets["sec"]
    eight_k_seconds = (1 + 2 * market_8k.DEFAULT_MAX_ISSUERS - capacity) / refill
    assert eight_k_seconds <= 0.5 * interval_seconds[market_8k.TASK_ID]
