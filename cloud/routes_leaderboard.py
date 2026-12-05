from __future__ import annotations

from datetime import date as Date, datetime, timedelta
import hashlib
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from cloud.db import Database
from cloud.normalize import normalize_class_code
from cloud.routes_admin import _check_admin


router = APIRouter()

LEADERBOARD_STATS_SQL = """
WITH dated_attempts AS (
  SELECT
    a.class_code,
    a.device_uuid,
    a.qid,
    a.correct,
    a.use_sec,
    a.level,
    a.attempt_id,
    a.received_at,
    COALESCE(NULLIF(TRIM(a.ts), ''), a.received_at) AS event_at
  FROM attempts_cloud AS a
  WHERE a.class_code IS NOT NULL
    AND TRIM(a.class_code) <> ''
    AND a.device_uuid IS NOT NULL
    AND TRIM(a.device_uuid) <> ''
    AND a.qid IS NOT NULL
    AND TRIM(a.qid) <> ''
    __WINDOW_FILTER__
),
ranked_attempts AS (
  SELECT
    d.class_code,
    d.device_uuid,
    d.qid,
    d.correct,
    d.use_sec,
    d.level,
    ROW_NUMBER() OVER (
      PARTITION BY d.class_code, d.device_uuid, d.qid
      ORDER BY d.event_at DESC, d.received_at DESC, d.attempt_id DESC
    ) AS attempt_order
  FROM dated_attempts AS d
)
SELECT
  r.class_code,
  r.device_uuid,
  dv.nickname,
  dv.real_name,
  COUNT(DISTINCT r.qid) AS done_count,
  SUM(
    CASE
      WHEN r.attempt_order = 1 AND r.correct = 1 THEN 1
      ELSE 0
    END
  ) AS correct_count,
  SUM(
    CASE
      WHEN r.attempt_order = 1 AND r.correct = 1
      THEN 1.0 + 0.25 * COALESCE(r.level, 0)
      ELSE 0
    END
  ) AS weighted_correct,
  COALESCE(
    AVG(
      CASE
        WHEN r.correct = 1
          AND r.use_sec IS NOT NULL
          AND r.use_sec > 0
        THEN r.use_sec
      END
    ),
    0
  ) AS avg_seconds
FROM ranked_attempts AS r
LEFT JOIN devices AS dv ON dv.device_uuid = r.device_uuid
GROUP BY r.class_code, r.device_uuid, dv.nickname, dv.real_name
ORDER BY r.class_code, r.device_uuid
"""

GLOBAL_LEADERBOARD_STATS_SQL = """
WITH dated_attempts AS (
  SELECT
    a.device_uuid,
    a.qid,
    a.correct,
    a.use_sec,
    a.level,
    a.attempt_id,
    a.received_at,
    COALESCE(NULLIF(TRIM(a.ts), ''), a.received_at) AS event_at
  FROM attempts_cloud AS a
  WHERE a.device_uuid IS NOT NULL
    AND TRIM(a.device_uuid) <> ''
    AND a.qid IS NOT NULL
    AND TRIM(a.qid) <> ''
    __WINDOW_FILTER__
),
ranked_attempts AS (
  SELECT
    d.device_uuid,
    d.qid,
    d.correct,
    d.use_sec,
    d.level,
    ROW_NUMBER() OVER (
      PARTITION BY d.device_uuid, d.qid
      ORDER BY
        COALESCE(d.event_at, '') DESC,
        COALESCE(d.received_at, '') DESC,
        d.attempt_id DESC
    ) AS attempt_order
  FROM dated_attempts AS d
)
SELECT
  r.device_uuid,
  dv.nickname,
  dv.real_name,
  COUNT(DISTINCT r.qid) AS done_count,
  SUM(
    CASE
      WHEN r.attempt_order = 1 AND r.correct = 1 THEN 1
      ELSE 0
    END
  ) AS correct_count,
  SUM(
    CASE
      WHEN r.attempt_order = 1 AND r.correct = 1
      THEN 1.0 + 0.25 * COALESCE(r.level, 0)
      ELSE 0
    END
  ) AS weighted_correct,
  COALESCE(
    AVG(
      CASE
        WHEN r.correct = 1
          AND r.use_sec IS NOT NULL
          AND r.use_sec > 0
        THEN r.use_sec
      END
    ),
    0
  ) AS avg_seconds
FROM ranked_attempts AS r
LEFT JOIN devices AS dv ON dv.device_uuid = r.device_uuid
GROUP BY r.device_uuid, dv.nickname, dv.real_name
ORDER BY r.device_uuid
"""


def _normalize_snapshot_date(value: Date | str | None) -> Date:
    if value is None:
        return Date.today()
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, Date):
        return value
    if isinstance(value, str):
        try:
            return Date.fromisoformat(value.strip())
        except ValueError as exc:
            raise ValueError("日期格式必须为 YYYY-MM-DD") from exc
    raise ValueError("日期格式必须为 YYYY-MM-DD")


def _window_details(
    snapshot_day: Date,
    since_days: int | None,
) -> tuple[str, str | None]:
    if since_days is None:
        return "all", None
    if isinstance(since_days, bool) or since_days < 1:
        raise ValueError("since_days must be a positive integer")
    window_label = f"{since_days}d"
    cutoff = snapshot_day - timedelta(days=since_days - 1)
    return window_label, cutoff.isoformat()


def _window_stats_sql(
    template: str,
    cutoff: str | None,
    snapshot_date: str | None = None,
) -> str:
    if cutoff is None:
        return template.replace("__WINDOW_FILTER__", "")
    event_filter = """
    AND SUBSTR(
      COALESCE(NULLIF(TRIM(a.ts), ''), a.received_at),
      1,
      10
    ) >= ?
    AND SUBSTR(
      COALESCE(NULLIF(TRIM(a.ts), ''), a.received_at),
      1,
      10
    ) <= ?
"""
    return template.replace("__WINDOW_FILTER__", event_filter)


def _device_key(device_uuid: str) -> str:
    return hashlib.sha256(device_uuid.strip().encode("utf-8")).hexdigest()[:16]


def _normalize_requested_device_key(value: str | None) -> str:
    if not isinstance(value, str):
        return ""
    normalized = value.strip().lower()
    return normalized if len(normalized) == 16 else ""


def _display_name(
    database: Database,
    row: Any,
    device_uuid: str,
) -> str:
    nickname = database.row_value(row, "nickname")
    if isinstance(nickname, str) and nickname.strip():
        return nickname.strip()

    real_name = database.row_value(row, "real_name")
    if isinstance(real_name, str):
        compact_name = "".join(real_name.split())
        if compact_name:
            return compact_name[0] + "*"

    suffix = device_uuid.strip()[-4:]
    return f"同学{suffix}"


def _aggregate_from_row(
    database: Database,
    row: Any,
    scope: str,
) -> dict[str, Any]:
    device_uuid = str(database.row_value(row, "device_uuid")).strip()
    done_count = int(database.row_value(row, "done_count") or 0)
    correct_count = int(database.row_value(row, "correct_count") or 0)
    weighted_correct = float(
        database.row_value(row, "weighted_correct") or 0
    )
    avg_seconds = float(database.row_value(row, "avg_seconds") or 0)
    accuracy = correct_count / done_count if done_count else 0.0
    accuracy_bonus = accuracy * done_count * 0.5
    breadth_bonus = done_count * 0.2
    speed_penalty = min(avg_seconds, 300.0) / 300.0 * 2.0
    score = weighted_correct + accuracy_bonus + breadth_bonus - speed_penalty
    return {
        "scope": scope,
        "class_code": (
            str(database.row_value(row, "class_code"))
            if scope == "class"
            else ""
        ),
        "device_key": _device_key(device_uuid),
        "display_name": _display_name(database, row, device_uuid),
        "done_count": done_count,
        "correct_count": correct_count,
        "weighted_correct": weighted_correct,
        "accuracy": accuracy,
        "avg_seconds": avg_seconds,
        "score": score,
    }


def _snapshot_rows(
    snapshot_date: str,
    window_label: str,
    computed_at: str,
    aggregates: list[dict[str, Any]],
) -> list[tuple[Any, ...]]:
    aggregates.sort(
        key=lambda item: (
            item["class_code"],
            -item["score"],
            -item["correct_count"],
            item["avg_seconds"],
            item["display_name"],
            item["device_key"],
        )
    )
    _apply_unique_display_names(aggregates)

    next_rank_by_group: dict[str, int] = {}
    snapshot_rows: list[tuple[Any, ...]] = []
    for item in aggregates:
        group = (
            item["class_code"] if item["scope"] == "class" else "global"
        )
        rank = next_rank_by_group.get(group, 1)
        next_rank_by_group[group] = rank + 1
        snapshot_rows.append(
            (
                snapshot_date,
                window_label,
                item["scope"],
                item["class_code"],
                item["device_key"],
                item["display_name"],
                item["done_count"],
                item["correct_count"],
                round(item["accuracy"], 6),
                round(item["avg_seconds"], 6),
                round(item["score"], 6),
                rank,
                computed_at,
            )
        )
    return snapshot_rows


def _sample(aggregates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ranked = sorted(
        aggregates,
        key=lambda item: (
            -item["score"],
            -item["correct_count"],
            item["avg_seconds"],
            item["display_name"],
            item["device_key"],
        ),
    )
    return [
        {
            "display_name": item["display_name"],
            "done_count": item["done_count"],
            "correct_count": item["correct_count"],
            "weighted_correct": round(item["weighted_correct"], 2),
            "score": round(item["score"], 2),
        }
        for item in ranked[:3]
    ]


def _display_name_suffix(position: int) -> str:
    if position <= 1:
        return ""
    if position <= 26:
        return f"·{chr(ord('A') + position - 1)}"
    return f"·{position}"


def _apply_unique_display_names(
    aggregates: list[dict[str, Any]],
) -> None:
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for item in aggregates:
        key = (
            item["scope"],
            item["class_code"],
            item["display_name"],
        )
        groups.setdefault(key, []).append(item)

    for items in groups.values():
        ordered = sorted(items, key=lambda item: item["device_key"])
        for position, item in enumerate(ordered, start=1):
            item["display_name"] += _display_name_suffix(position)


def rebuild_leaderboard(
    database: Database,
    date: Date | str | None = None,
    since_days: int | None = None,
) -> dict[str, Any]:
    """Rebuild cumulative class and global leaderboard snapshots."""
    started_at = time.perf_counter()
    snapshot_day = _normalize_snapshot_date(date)
    window_label, cutoff = _window_details(snapshot_day, since_days)
    snapshot_date = snapshot_day.isoformat()
    computed_at = datetime.now().isoformat(timespec="seconds")
    class_stats_sql = _window_stats_sql(
        LEADERBOARD_STATS_SQL,
        cutoff,
        snapshot_date,
    )
    global_stats_sql = _window_stats_sql(
        GLOBAL_LEADERBOARD_STATS_SQL,
        cutoff,
        snapshot_date,
    )
    stats_params = (
        (cutoff, snapshot_date) if cutoff is not None else ()
    )

    with database.transaction() as connection:
        aggregate_rows = database.fetchall(
            connection,
            class_stats_sql,
            stats_params,
        )
        global_aggregate_rows = database.fetchall(
            connection,
            global_stats_sql,
            stats_params,
        )

        class_aggregates = [
            _aggregate_from_row(database, row, "class")
            for row in aggregate_rows
        ]
        global_aggregates = [
            _aggregate_from_row(database, row, "global")
            for row in global_aggregate_rows
        ]
        class_rows = _snapshot_rows(
            snapshot_date,
            window_label,
            computed_at,
            class_aggregates,
        )
        global_rows = _snapshot_rows(
            snapshot_date,
            window_label,
            computed_at,
            global_aggregates,
        )
        leaderboard_rows = class_rows + global_rows

        database.execute(
            connection,
            """
            DELETE FROM leaderboard_v2
            WHERE snapshot_date = ? AND window_label = ?
            """,
            (snapshot_date, window_label),
        )
        for row in leaderboard_rows:
            database.execute(
                connection,
                """
                INSERT INTO leaderboard_v2
                  (snapshot_date, window_label, scope, class_code, device_key,
                   display_name, done_count, correct_count, accuracy,
                   avg_seconds, score, rank, computed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                row,
            )

    elapsed_ms = round((time.perf_counter() - started_at) * 1000.0, 2)
    return {
        "rows": len(leaderboard_rows),
        "class_rows": len(class_rows),
        "global_rows": len(global_rows),
        "window_label": window_label,
        "elapsed_ms": elapsed_ms,
        "snapshot_date": snapshot_date,
        "sample": _sample(global_aggregates),
    }


def _snapshot_exists(
    database: Database,
    snapshot_date: str,
    window_label: str = "all",
) -> bool:
    with database.connection() as connection:
        row = database.fetchone(
            connection,
            """
            SELECT 1 AS present
            FROM leaderboard_v2
            WHERE snapshot_date = ? AND window_label = ?
              AND scope = 'global'
            LIMIT 1
            """,
            (snapshot_date, window_label),
        )
    return row is not None


def schedule_today_leaderboard_if_missing(database: Database) -> threading.Thread:
    """Build today's cumulative snapshot in the background when absent."""

    def run() -> None:
        snapshot_date = Date.today().isoformat()
        try:
            if _snapshot_exists(database, snapshot_date):
                print(
                    f"[leaderboard] snapshot ready date={snapshot_date}",
                    flush=True,
                )
                return
            result = rebuild_leaderboard(database, snapshot_date)
            print(
                "[leaderboard] bootstrap snapshot "
                f"date={result['snapshot_date']} "
                f"window={result['window_label']} rows={result['rows']} "
                f"elapsed_ms={result['elapsed_ms']}",
                flush=True,
            )
        except Exception as exc:
            print(
                "[leaderboard] bootstrap failed "
                f"date={snapshot_date} error={type(exc).__name__}: {exc}",
                flush=True,
            )

    thread = threading.Thread(
        target=run,
        name="leaderboard-cumulative-bootstrap",
        daemon=True,
    )
    thread.start()
    return thread


def _public_item(
    database: Database,
    row: Any,
    me_device_keys: set[str],
) -> dict:
    device_key = str(database.row_value(row, "device_key"))
    return {
        "rank": int(database.row_value(row, "rank")),
        "display_name": str(database.row_value(row, "display_name")),
        "done_count": int(database.row_value(row, "done_count")),
        "correct_count": int(database.row_value(row, "correct_count")),
        "accuracy": round(float(database.row_value(row, "accuracy")), 4),
        "avg_seconds": round(float(database.row_value(row, "avg_seconds")), 1),
        "score": round(float(database.row_value(row, "score")), 2),
        "is_me": device_key in me_device_keys,
    }


@router.post("/api/admin/leaderboard/rebuild")
def rebuild_leaderboard_admin(
    request: Request,
    date: str | None = None,
    since_days: int | None = Query(default=None, ge=1),
) -> dict:
    _check_admin(request)
    try:
        return rebuild_leaderboard(
            request.app.state.database,
            date,
            since_days,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/leaderboard")
def get_leaderboard(
    request: Request,
    class_code: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    device_key: str | None = None,
    device_uuid: str | None = None,
    since_days: int | None = Query(default=None, ge=1),
) -> dict:
    normalized_class_code = normalize_class_code(class_code)
    scope = "class" if normalized_class_code else "global"
    snapshot_class_code = normalized_class_code if scope == "class" else ""
    public_class_code = normalized_class_code if scope == "class" else None
    me_device_keys = set()
    requested_device_key = _normalize_requested_device_key(device_key)
    if requested_device_key:
        me_device_keys.add(requested_device_key)
    if isinstance(device_uuid, str) and device_uuid.strip():
        me_device_keys.add(_device_key(device_uuid))
    try:
        window_label, _ = _window_details(Date.today(), since_days)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    database = request.app.state.database

    with database.transaction() as connection:
        latest = database.fetchone(
            connection,
            """
            SELECT MAX(snapshot_date) AS snapshot_date
            FROM leaderboard_v2
            WHERE window_label = ? AND scope = ? AND class_code = ?
            """,
            (window_label, scope, snapshot_class_code),
        )
        snapshot_date = (
            database.row_value(latest, "snapshot_date") if latest is not None else None
        )
        if not snapshot_date:
            return {
                "scope": scope,
                "class_code": public_class_code,
                "window_label": window_label,
                "snapshot_date": None,
                "computed_at": None,
                "total_students": 0,
                "items": [],
                "me": None,
            }

        summary = database.fetchone(
            connection,
            """
            SELECT COUNT(*) AS total_students, MAX(computed_at) AS computed_at
            FROM leaderboard_v2
            WHERE snapshot_date = ? AND window_label = ?
              AND scope = ? AND class_code = ?
            """,
            (snapshot_date, window_label, scope, snapshot_class_code),
        )
        item_rows = database.fetchall(
            connection,
            """
            SELECT
              rank, device_key, display_name, done_count, correct_count,
              accuracy, avg_seconds, score
            FROM leaderboard_v2
            WHERE snapshot_date = ? AND window_label = ?
              AND scope = ? AND class_code = ?
            ORDER BY rank, device_key
            LIMIT ?
            """,
            (
                snapshot_date,
                window_label,
                scope,
                snapshot_class_code,
                limit,
            ),
        )
        me = None
        if me_device_keys:
            ordered_me_keys = sorted(me_device_keys)
            first_me_key = ordered_me_keys[0]
            second_me_key = (
                ordered_me_keys[1]
                if len(ordered_me_keys) > 1
                else first_me_key
            )
            me_row = database.fetchone(
                connection,
                """
                SELECT
                  rank, device_key, display_name, done_count, correct_count,
                  accuracy, avg_seconds, score
                FROM leaderboard_v2
                WHERE snapshot_date = ? AND window_label = ?
                  AND scope = ? AND class_code = ?
                  AND device_key IN (?, ?)
                """,
                (
                    snapshot_date,
                    window_label,
                    scope,
                    snapshot_class_code,
                    first_me_key,
                    second_me_key,
                ),
            )
            if me_row is not None:
                me = _public_item(database, me_row, set())
                me.pop("is_me")

    return {
        "scope": scope,
        "class_code": public_class_code,
        "window_label": window_label,
        "snapshot_date": snapshot_date,
        "computed_at": database.row_value(summary, "computed_at"),
        "total_students": int(database.row_value(summary, "total_students") or 0),
        "items": [
            _public_item(database, row, me_device_keys) for row in item_rows
        ],
        "me": me,
    }
