"""Shared fixtures. Database tests need a disposable Postgres 16 named by TEST_DATABASE_URL.

Locally, for example:
    docker run --rm -d --name ss-test-pg -p 127.0.0.1:55432:5432 -e POSTGRES_PASSWORD=test postgres:16
    export TEST_DATABASE_URL=postgresql://postgres:test@127.0.0.1:55432/postgres

Without it the database tests are skipped locally and fail in CI.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator

import psycopg2
import pytest
from psycopg2 import sql
from psycopg2.extensions import connection as Connection
from psycopg2.extensions import make_dsn, parse_dsn


@pytest.fixture
def connect_test_db() -> Iterator[Callable[[], Connection]]:
    """Create an empty database for one test; yield a function that opens connections to it."""
    admin_url = os.getenv("TEST_DATABASE_URL")
    if not admin_url:
        message = "TEST_DATABASE_URL is not set (see tests/conftest.py)"
        if os.getenv("CI"):
            pytest.fail(message)
        pytest.skip(message)

    name = f"ss_test_{uuid.uuid4().hex[:12]}"
    admin = psycopg2.connect(admin_url)
    admin.autocommit = True
    with admin.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))

    dsn = make_dsn(**{**parse_dsn(admin_url), "dbname": name})
    opened: list[Connection] = []

    def connect() -> Connection:
        conn = psycopg2.connect(dsn)
        opened.append(conn)
        return conn

    try:
        yield connect
    finally:
        for conn in opened:
            conn.close()
        with admin.cursor() as cursor:
            cursor.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
        admin.close()


@pytest.fixture
def connect_app_db(connect_test_db) -> Callable[[], Connection]:
    """Like ``connect_test_db``, with the real migrations applied and the app schema on the search path."""
    from orchestration.migrations import run_migrations

    run_migrations(connect_test_db())

    def connect() -> Connection:
        conn = connect_test_db()
        with conn.cursor() as cursor:
            cursor.execute("SET search_path TO sentinel_stream, public")
        conn.commit()
        return conn

    return connect


ADMIN_PASSWORD = "test-admin-password"


@pytest.fixture
def api_client(connect_app_db, monkeypatch, tmp_path):
    """A TestClient over a migrated database, with auth configured. Not signed in."""
    from fastapi.testclient import TestClient

    from api.app import create_app

    monkeypatch.setenv("AUTH_SESSION_SECRET", "s" * 40)
    monkeypatch.setenv("AUTH_ADMIN_PASSWORD", ADMIN_PASSWORD)
    monkeypatch.delenv("AUTH_COOKIE_SECURE", raising=False)
    app = create_app(version="test", web_dist=tmp_path / "missing", connect=connect_app_db)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def signed_in_client(api_client):
    """``api_client`` signed in as the bootstrap admin."""
    response = api_client.post("/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD})
    assert response.status_code == 200, response.text
    return api_client


class RecordingNotifier:
    """Stands in for Slack: records each alert it is sent, or raises ``fail_with`` instead."""

    channel = "slack"

    def __init__(self) -> None:
        self.sent: list = []
        self.news: list = []
        self.fail_with: Exception | None = None
        self.closed = 0

    def send(self, alert) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.sent.append(alert)

    def send_news(self, news) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.news.append(news)

    def close(self) -> None:
        self.closed += 1


@pytest.fixture(autouse=True)
def no_claude_key(monkeypatch) -> None:
    """No test reaches the Claude API, even with a developer's key in the environment; a test that
    needs the key set sets it itself."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def notifier(monkeypatch) -> RecordingNotifier:
    """Every test that polls SEC gets this instead of the real Slack notifier, so none reach Slack."""
    from alerts import slack

    recorder = RecordingNotifier()
    monkeypatch.setattr(slack.SlackNotifier, "from_env", lambda: recorder)
    return recorder
