from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from cloud.routes_admin import _check_admin


router = APIRouter()

ALLOWED_EVENT_TYPES = {
    "session_start",
    "session_heartbeat",
    "session_end",
}
START_DEDUPLICATION_SECONDS = 60
MAX_DURATION_SECONDS = 86400


async def _json_object(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    return payload


def _optional_text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _duration_seconds(value: object) -> int:
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(status_code=400, detail="停留时长必须是整数秒")
    if value < 0 or value > MAX_DURATION_SECONDS:
        raise HTTPException(
            status_code=400,
            detail=f"停留时长必须在 0 到 {MAX_DURATION_SECONDS} 秒之间",
        )
    return value


def _timestamp_is_recent(raw_timestamp: object, now: datetime) -> bool:
    if raw_timestamp is None:
        return False
    try:
        timestamp = datetime.fromisoformat(str(raw_timestamp))
    except ValueError:
        return False
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=now.tzinfo)
    return abs((now - timestamp).total_seconds()) < START_DEDUPLICATION_SECONDS


def _date_window(days: int) -> tuple[date, date, str, str]:
    today = date.today()
    start = today - timedelta(days=days - 1)
    return start, today, start.isoformat(), today.isoformat()


def _average_seconds(total_seconds: int, session_count: int) -> int:
    if session_count <= 0:
        return 0
    return int(round(total_seconds / session_count))


@router.post("/api/telemetry/ping")
async def telemetry_ping(request: Request) -> dict[str, Any]:
    payload = await _json_object(request)
    device_uuid = _optional_text(payload.get("device_uuid"))
    if not device_uuid:
        raise HTTPException(status_code=400, detail="设备标识不能为空")

    event_type = _optional_text(payload.get("event_type"))
    if event_type not in ALLOWED_EVENT_TYPES:
        raise HTTPException(status_code=400, detail="事件类型不正确")

    reported_duration = _duration_seconds(payload.get("duration_sec", 0))
    duration_sec = (
        None if event_type == "session_start" else reported_duration
    )
    now = datetime.now().astimezone()
    created_at = now.isoformat(timespec="seconds")

    database = request.app.state.database
    with database.transaction() as connection:
        if event_type == "session_start":
            latest = database.fetchone(
                connection,
                """
                SELECT created_at
                FROM usage_events
                WHERE device_uuid = ? AND event_type = 'session_start'
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                """,
                (device_uuid,),
            )
            if latest is not None and _timestamp_is_recent(
                database.row_value(latest, "created_at"), now
            ):
                return {"ok": True, "skipped": True}

        database.execute(
            connection,
            """
            INSERT INTO usage_events
              (device_uuid, class_code, nickname, app_version, platform,
               event_type, duration_sec, event_date, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                device_uuid,
                _optional_text(payload.get("class_code")),
                _optional_text(payload.get("nickname")),
                _optional_text(payload.get("app_version")),
                _optional_text(payload.get("platform")),
                event_type,
                duration_sec,
                now.date().isoformat(),
                created_at,
            ),
        )
    return {"ok": True}


@router.get("/api/admin/usage/stats")
def usage_stats(
    request: Request,
    days: int = Query(default=7, ge=1, le=365),
) -> dict[str, Any]:
    _check_admin(request)
    _, today, start_date, end_date = _date_window(days)
    database = request.app.state.database

    with database.connection() as connection:
        rows = database.fetchall(
            connection,
            """
            SELECT
              event_date,
              COUNT(DISTINCT device_uuid) AS active_devices,
              SUM(
                CASE WHEN event_type = 'session_start' THEN 1 ELSE 0 END
              ) AS sessions,
              SUM(
                CASE
                  WHEN event_type IN ('session_heartbeat', 'session_end')
                  THEN COALESCE(duration_sec, 0)
                  ELSE 0
                END
              ) AS duration_seconds
            FROM usage_events
            WHERE event_date >= ? AND event_date <= ?
            GROUP BY event_date
            ORDER BY event_date
            """,
            (start_date, end_date),
        )
        totals_row = database.fetchone(
            connection,
            """
            SELECT
              COUNT(DISTINCT device_uuid) AS active_devices,
              SUM(
                CASE WHEN event_type = 'session_start' THEN 1 ELSE 0 END
              ) AS sessions,
              SUM(
                CASE
                  WHEN event_type IN ('session_heartbeat', 'session_end')
                  THEN COALESCE(duration_sec, 0)
                  ELSE 0
                END
              ) AS duration_seconds
            FROM usage_events
            WHERE event_date >= ? AND event_date <= ?
            """,
            (start_date, end_date),
        )

    by_date = {
        str(database.row_value(row, "event_date")): row for row in rows
    }
    daily: list[dict[str, Any]] = []
    cursor = today - timedelta(days=days - 1)
    while cursor <= today:
        date_key = cursor.isoformat()
        row = by_date.get(date_key)
        sessions = int(database.row_value(row, "sessions") or 0) if row else 0
        duration_seconds = (
            int(database.row_value(row, "duration_seconds") or 0) if row else 0
        )
        daily.append(
            {
                "date": date_key,
                "active_devices": (
                    int(database.row_value(row, "active_devices") or 0)
                    if row
                    else 0
                ),
                "sessions": sessions,
                "avg_seconds": _average_seconds(duration_seconds, sessions),
            }
        )
        cursor += timedelta(days=1)

    total_sessions = int(
        database.row_value(totals_row, "sessions") or 0
    )
    total_duration = int(
        database.row_value(totals_row, "duration_seconds") or 0
    )
    return {
        "days": days,
        "daily": daily,
        "totals": {
            "active_devices": int(
                database.row_value(totals_row, "active_devices") or 0
            ),
            "sessions": total_sessions,
            "avg_seconds": _average_seconds(total_duration, total_sessions),
        },
    }


@router.get("/api/admin/usage/users")
def usage_users(
    request: Request,
    days: int = Query(default=30, ge=1, le=365),
    limit: int = Query(default=200, ge=1, le=1000),
) -> dict[str, Any]:
    _check_admin(request)
    _, _, start_date, end_date = _date_window(days)
    database = request.app.state.database

    with database.connection() as connection:
        rows = database.fetchall(
            connection,
            """
            WITH recent_usage AS (
              SELECT
                device_uuid,
                COUNT(DISTINCT event_date) AS active_days,
                SUM(
                  CASE
                    WHEN event_type IN ('session_heartbeat', 'session_end')
                    THEN COALESCE(duration_sec, 0)
                    ELSE 0
                  END
                ) AS total_seconds
              FROM usage_events
              WHERE event_date >= ? AND event_date <= ?
              GROUP BY device_uuid
              ORDER BY MAX(event_date) DESC, device_uuid ASC
              LIMIT ?
            ),
            lifetime_usage AS (
              SELECT
                device_uuid,
                MIN(event_date) AS first_seen,
                MAX(event_date) AS last_seen
              FROM usage_events
              GROUP BY device_uuid
            ),
            attempt_summary AS (
              SELECT
                device_uuid,
                COUNT(*) AS attempts,
                SUM(CASE WHEN correct = 1 THEN 1 ELSE 0 END) AS correct
              FROM attempts_cloud
              GROUP BY device_uuid
            )
            SELECT
              recent_usage.device_uuid,
              COALESCE(
                NULLIF(devices.nickname, ''),
                (
                  SELECT usage_events.nickname
                  FROM usage_events
                  WHERE usage_events.device_uuid =
                        recent_usage.device_uuid
                    AND COALESCE(usage_events.nickname, '') <> ''
                  ORDER BY usage_events.event_date DESC,
                           usage_events.id DESC
                  LIMIT 1
                ),
                ''
              ) AS nickname,
              COALESCE(
                NULLIF(devices.class_code, ''),
                (
                  SELECT usage_events.class_code
                  FROM usage_events
                  WHERE usage_events.device_uuid =
                        recent_usage.device_uuid
                    AND COALESCE(usage_events.class_code, '') <> ''
                  ORDER BY usage_events.event_date DESC,
                           usage_events.id DESC
                  LIMIT 1
                ),
                ''
              ) AS class_code,
              COALESCE(
                (
                  SELECT usage_events.platform
                  FROM usage_events
                  WHERE usage_events.device_uuid =
                        recent_usage.device_uuid
                    AND COALESCE(usage_events.platform, '') <> ''
                  ORDER BY usage_events.event_date DESC,
                           usage_events.id DESC
                  LIMIT 1
                ),
                ''
              ) AS platform,
              lifetime_usage.first_seen,
              lifetime_usage.last_seen,
              recent_usage.active_days,
              recent_usage.total_seconds,
              COALESCE(attempt_summary.attempts, 0) AS attempts,
              COALESCE(attempt_summary.correct, 0) AS correct
            FROM recent_usage
            JOIN lifetime_usage
              ON lifetime_usage.device_uuid = recent_usage.device_uuid
            LEFT JOIN devices
              ON devices.device_uuid = recent_usage.device_uuid
            LEFT JOIN attempt_summary
              ON attempt_summary.device_uuid = recent_usage.device_uuid
            ORDER BY lifetime_usage.last_seen DESC,
                     recent_usage.device_uuid ASC
            """,
            (start_date, end_date, limit),
        )

    items: list[dict[str, Any]] = []
    for row in rows:
        attempts = int(database.row_value(row, "attempts") or 0)
        correct = int(database.row_value(row, "correct") or 0)
        items.append(
            {
                "device_uuid": str(
                    database.row_value(row, "device_uuid") or ""
                ),
                "nickname": str(database.row_value(row, "nickname") or ""),
                "class_code": str(
                    database.row_value(row, "class_code") or ""
                ),
                "platform": str(database.row_value(row, "platform") or ""),
                "first_seen": database.row_value(row, "first_seen"),
                "last_seen": database.row_value(row, "last_seen"),
                "active_days": int(
                    database.row_value(row, "active_days") or 0
                ),
                "total_seconds": int(
                    database.row_value(row, "total_seconds") or 0
                ),
                "attempts": attempts,
                "correct": correct,
                "accuracy": (
                    round(correct / attempts, 3) if attempts else 0.0
                ),
            }
        )
    return {"items": items}
