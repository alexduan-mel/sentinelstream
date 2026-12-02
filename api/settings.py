"""Settings the owner changes in the app (ADR 0032): so far, the switch for news alerts in Slack.

The switch is read just before each news message is sent (``alerts.news_push``), so turning it off
stops the next one. Filing alerts never read it. Turning it back on sends only news judged after
that; what was skipped while it was off stays skipped.
"""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter
from psycopg2.extras import Json
from pydantic import BaseModel

from alerts.news_push import SETTING
from api.auth import CurrentUser
from api.db import DbConn

router = APIRouter(prefix="/api", tags=["settings"])


class NewsAlertsSetting(BaseModel):
    enabled: bool
    updated_at: datetime | None
    updated_by: str | None


class NewsAlertsChange(BaseModel):
    enabled: bool


def _read(conn) -> NewsAlertsSetting:
    with conn.cursor() as cursor:
        cursor.execute("SELECT value, updated_at, updated_by FROM app_settings WHERE key = %s", (SETTING,))
        row = cursor.fetchone()
    if row is None:
        return NewsAlertsSetting(enabled=True, updated_at=None, updated_by=None)
    value, updated_at, updated_by = row
    return NewsAlertsSetting(enabled=value.get("enabled") is not False, updated_at=updated_at, updated_by=updated_by)


@router.get("/settings/news-alerts", response_model=NewsAlertsSetting)
def get_news_alerts(conn: DbConn) -> NewsAlertsSetting:
    return _read(conn)


@router.put("/settings/news-alerts", response_model=NewsAlertsSetting)
def put_news_alerts(body: NewsAlertsChange, conn: DbConn, user: CurrentUser) -> NewsAlertsSetting:
    """Turn news alerts in Slack on or off; takes effect before the next message."""
    with conn.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO app_settings (key, value, updated_at, updated_by)
            VALUES (%s, %s, NOW(), %s)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW(),
                                            updated_by = EXCLUDED.updated_by
            """,
            (SETTING, Json({"enabled": body.enabled}), user.username),
        )
    conn.commit()
    return _read(conn)
