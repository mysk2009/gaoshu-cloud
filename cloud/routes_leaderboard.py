from __future__ import annotations

from datetime import date as Date, datetime, timedelta
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from cloud.db import Database
from cloud.normalize import normalize_class_code, normalize_student_no
from cloud.routes_admin import _check_admin


router = APIRouter()

LEADERBOARD_STATS_SQL = """
WITH dated_attempts AS (
  SELECT
    a.class_code,
    a.student_no,
    a.qid,
    a.correct,
    a.use_sec,
    a.attempt_id,
    a.received_at,
    COALESCE(NULLIF(TRIM(a.ts), ''), a.received_at) AS event_at
  FROM attempts_cloud AS a
  WHERE a.class_code IS NOT NULL
    AND TRIM(a.class_code) <> ''
    AND a.student_no IS NOT NULL
    AND TRIM(a.student_no) <> ''
    AND a.qid IS NOT NULL
    AND TRIM(a.qid) <> ''
    __WINDOW_FILTER__
),
ranked_attempts AS (
  SELECT
    d.class_code,
    d.student_no,
    d.qid,
    d.correct,
    d.use_sec,
    ROW_NUMBER() OVER (
      PARTITION BY d.class_code, d.student_no, d.qid
      ORDER BY d.event_at DESC, d.received_at DESC, d.attempt_id DESC
    ) AS attempt_order
  FROM dated_attempts AS d
)
SELECT
  r.class_code,
  r.student_no,
  COUNT(DISTINCT r.qid) AS done_count,
  SUM(
    CASE
      WHEN r.attempt_order = 1 AND r.correct = 1 THEN 1
      ELSE 0
    END
  ) AS correct_count,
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
GROUP BY r.class_code, r.student_no
ORDER BY r.class_code, r.student_no
"""

GLOBAL_LEADERBOARD_STATS_SQL = """
WITH dated_attempts AS (
  SELECT
    CASE
      WHEN a.student_no IS NOT NULL AND TRIM(a.student_no) <> ''
        THEN UPPER(TRIM(a.student_no))
      ELSE '访客-' || SUBSTR(COALESCE(a.device_uuid, ''), 1, 6)
    END AS student_no,
    CASE
      WHEN a.student_no IS NOT NULL AND TRIM(a.student_no) <> ''
        THEN 'student:' || UPPER(TRIM(a.student_no))
      ELSE 'device:' || SUBSTR(COALESCE(a.device_uuid, ''), 1, 8)
    END AS identity_key,
    a.qid,
    a.correct,
    a.use_sec,
    a.attempt_id,
    a.device_uuid,
    a.received_at,
    COALESCE(NULLIF(TRIM(a.ts), ''), a.received_at) AS event_at
  FROM attempts_cloud AS a
  WHERE a.qid IS NOT NULL
    AND TRIM(a.qid) <> ''
    __WINDOW_FILTER__
),
ranked_attempts AS (
  SELECT
    d.student_no,
    d.identity_key,
    d.qid,
    d.correct,
    d.use_sec,
    ROW_NUMBER() OVER (
      PARTITION BY d.identity_key, d.qid
      ORDER BY
        COALESCE(d.event_at, '') DESC,
        COALESCE(d.received_at, '') DESC,
        d.attempt_id DESC,
        d.device_uuid DESC
    ) AS attempt_order
  FROM dated_attempts AS d
)
SELECT
  r.student_no,
  COUNT(DISTINCT r.qid) AS done_count,
  SUM(
    CASE
      WHEN r.attempt_order = 1 AND r.correct = 1 THEN 1
      ELSE 0
    END
  ) AS correct_count,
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
GROUP BY r.student_no
ORDER BY r.student_no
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


def _window_stats_sql(template: str, cutoff: str | None) -> str:
    if cutoff is None:
        return template.replace("__WINDOW_FILTER__", "")
    event_filter = """
    AND SUBSTR(
      COALESCE(NULLIF(TRIM(a.ts), ''), a.received_at),
      1,
      10
    ) >= ?
"""
    return template.replace("__WINDOW_FILTER__", event_filter)


def _aggregate_from_row(
    database: Database,
    row: Any,
    scope: str,
) -> dict[str, Any]:
    done_count = int(database.row_value(row, "done_count") or 0)
    correct_count = int(database.row_value(row, "correct_count") or 0)
    avg_seconds = float(database.row_value(row, "avg_seconds") or 0)
    accuracy = correct_count / done_count if done_count else 0.0
    score = (
        correct_count * 1.0
        + done_count * 0.2
        - min(avg_seconds, 300.0) / 300.0 * 2.0
    )
    return {
        "scope": scope,
        "class_code": (
            str(database.row_value(row, "class_code"))
            if scope == "class"
            else ""
        ),
        "student_no": str(database.row_value(row, "student_no")),
        "done_count": done_count,
        "correct_count": correct_count,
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
            item["student_no"],
        )
    )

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
                item["student_no"],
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
            item["student_no"],
        ),
    )
    return [
        {
            "student_no": item["student_no"],
            "done_count": item["done_count"],
            "correct_count": item["correct_count"],
            "score": round(item["score"], 2),
        }
        for item in ranked[:3]
    ]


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
    class_stats_sql = _window_stats_sql(LEADERBOARD_STATS_SQL, cutoff)
    global_stats_sql = _window_stats_sql(
        GLOBAL_LEADERBOARD_STATS_SQL,
        cutoff,
    )
    stats_params = (cutoff,) if cutoff is not None else ()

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
            DELETE FROM leaderboard_snapshot
            WHERE snapshot_date = ? AND window_label = ?
            """,
            (snapshot_date, window_label),
        )
        for row in leaderboard_rows:
            database.execute(
                connection,
                """
                INSERT INTO leaderboard_snapshot
                  (snapshot_date, window_label, scope, class_code, student_no,
                   done_count, correct_count, accuracy, avg_seconds,
                   score, rank, computed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            FROM leaderboard_snapshot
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


def _public_item(database: Database, row: Any, me_student_no: str | None) -> dict:
    student_no = str(database.row_value(row, "student_no"))
    return {
        "rank": int(database.row_value(row, "rank")),
        "student_no": student_no,
        "done_count": int(database.row_value(row, "done_count")),
        "correct_count": int(database.row_value(row, "correct_count")),
        "accuracy": round(float(database.row_value(row, "accuracy")), 4),
        "avg_seconds": round(float(database.row_value(row, "avg_seconds")), 1),
        "score": round(float(database.row_value(row, "score")), 2),
        "is_me": bool(me_student_no and student_no == me_student_no),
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
    student_no: str | None = None,
    since_days: int | None = Query(default=None, ge=1),
) -> dict:
    normalized_class_code = normalize_class_code(class_code)
    scope = "class" if normalized_class_code else "global"
    snapshot_class_code = normalized_class_code if scope == "class" else ""
    public_class_code = normalized_class_code if scope == "class" else None
    me_student_no = normalize_student_no(student_no) or None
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
            FROM leaderboard_snapshot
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
            FROM leaderboard_snapshot
            WHERE snapshot_date = ? AND window_label = ?
              AND scope = ? AND class_code = ?
            """,
            (snapshot_date, window_label, scope, snapshot_class_code),
        )
        item_rows = database.fetchall(
            connection,
            """
            SELECT
              rank, student_no, done_count, correct_count,
              accuracy, avg_seconds, score
            FROM leaderboard_snapshot
            WHERE snapshot_date = ? AND window_label = ?
              AND scope = ? AND class_code = ?
            ORDER BY rank, student_no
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
        if me_student_no:
            me_row = database.fetchone(
                connection,
                """
                SELECT
                  rank, student_no, done_count, correct_count,
                  accuracy, avg_seconds, score
                FROM leaderboard_snapshot
                WHERE snapshot_date = ? AND window_label = ?
                  AND scope = ? AND class_code = ?
                  AND student_no = ?
                """,
                (
                    snapshot_date,
                    window_label,
                    scope,
                    snapshot_class_code,
                    me_student_no,
                ),
            )
            if me_row is not None:
                me = _public_item(database, me_row, None)
                me.pop("is_me")

    return {
        "scope": scope,
        "class_code": public_class_code,
        "window_label": window_label,
        "snapshot_date": snapshot_date,
        "computed_at": database.row_value(summary, "computed_at"),
        "total_students": int(database.row_value(summary, "total_students") or 0),
        "items": [
            _public_item(database, row, me_student_no) for row in item_rows
        ],
        "me": me,
    }
