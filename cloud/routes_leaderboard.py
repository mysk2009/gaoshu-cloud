from __future__ import annotations

from datetime import date as Date, datetime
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
    AND SUBSTR(
      COALESCE(NULLIF(TRIM(a.ts), ''), a.received_at),
      1,
      10
    ) = ?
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


def rebuild_leaderboard(
    database: Database,
    date: Date | str | None = None,
) -> dict[str, Any]:
    """Rebuild one day's class leaderboard snapshot from cloud attempts."""
    started_at = time.perf_counter()
    snapshot_day = _normalize_snapshot_date(date)
    snapshot_date = snapshot_day.isoformat()
    computed_at = datetime.now().isoformat(timespec="seconds")

    with database.transaction() as connection:
        aggregate_rows = database.fetchall(
            connection,
            LEADERBOARD_STATS_SQL,
            (snapshot_date,),
        )

        aggregates: list[dict[str, Any]] = []
        for row in aggregate_rows:
            done_count = int(database.row_value(row, "done_count") or 0)
            correct_count = int(database.row_value(row, "correct_count") or 0)
            avg_seconds = float(database.row_value(row, "avg_seconds") or 0)
            accuracy = correct_count / done_count if done_count else 0.0
            score = (
                correct_count * 1.0
                + done_count * 0.2
                - min(avg_seconds, 300.0) / 300.0 * 2.0
            )
            aggregates.append(
                {
                    "class_code": str(database.row_value(row, "class_code")),
                    "student_no": str(database.row_value(row, "student_no")),
                    "done_count": done_count,
                    "correct_count": correct_count,
                    "accuracy": accuracy,
                    "avg_seconds": avg_seconds,
                    "score": score,
                }
            )

        aggregates.sort(
            key=lambda item: (
                item["class_code"],
                -item["score"],
                -item["correct_count"],
                item["avg_seconds"],
                item["student_no"],
            )
        )

        next_rank_by_class: dict[str, int] = {}
        leaderboard_rows: list[tuple[Any, ...]] = []
        for item in aggregates:
            class_code = item["class_code"]
            rank = next_rank_by_class.get(class_code, 1)
            next_rank_by_class[class_code] = rank + 1
            leaderboard_rows.append(
                (
                    snapshot_date,
                    class_code,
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

        database.execute(
            connection,
            "DELETE FROM leaderboard_daily WHERE snapshot_date = ?",
            (snapshot_date,),
        )
        for row in leaderboard_rows:
            database.execute(
                connection,
                """
                INSERT INTO leaderboard_daily
                  (snapshot_date, class_code, student_no, done_count,
                   correct_count, accuracy, avg_seconds, score, rank,
                   computed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                row,
            )

    elapsed_ms = round((time.perf_counter() - started_at) * 1000.0, 2)
    return {
        "rows": len(leaderboard_rows),
        "elapsed_ms": elapsed_ms,
        "snapshot_date": snapshot_date,
    }


def _snapshot_exists(database: Database, snapshot_date: str) -> bool:
    with database.connection() as connection:
        row = database.fetchone(
            connection,
            """
            SELECT 1 AS present
            FROM leaderboard_daily
            WHERE snapshot_date = ?
            LIMIT 1
            """,
            (snapshot_date,),
        )
    return row is not None


def schedule_today_leaderboard_if_missing(database: Database) -> threading.Thread:
    """Check today's snapshot in the background and build it when absent."""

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
                f"date={result['snapshot_date']} rows={result['rows']} "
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
        name="leaderboard-daily-bootstrap",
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
def rebuild_leaderboard_admin(request: Request, date: str | None = None) -> dict:
    _check_admin(request)
    try:
        return rebuild_leaderboard(request.app.state.database, date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/leaderboard")
def get_leaderboard(
    request: Request,
    class_code: str = "",
    limit: int = Query(default=20, ge=1, le=100),
    student_no: str | None = None,
) -> dict:
    normalized_class_code = normalize_class_code(class_code)
    if not normalized_class_code:
        raise HTTPException(status_code=400, detail="请先加入班级。")
    me_student_no = normalize_student_no(student_no) if student_no else None
    database = request.app.state.database

    with database.transaction() as connection:
        latest = database.fetchone(
            connection,
            """
            SELECT MAX(snapshot_date) AS snapshot_date
            FROM leaderboard_daily
            WHERE class_code = ?
            """,
            (normalized_class_code,),
        )
        snapshot_date = (
            database.row_value(latest, "snapshot_date") if latest is not None else None
        )
        if not snapshot_date:
            return {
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
            FROM leaderboard_daily
            WHERE snapshot_date = ? AND class_code = ?
            """,
            (snapshot_date, normalized_class_code),
        )
        item_rows = database.fetchall(
            connection,
            """
            SELECT
              rank, student_no, done_count, correct_count,
              accuracy, avg_seconds, score
            FROM leaderboard_daily
            WHERE snapshot_date = ? AND class_code = ?
            ORDER BY rank, student_no
            LIMIT ?
            """,
            (snapshot_date, normalized_class_code, limit),
        )
        me = None
        if me_student_no:
            me_row = database.fetchone(
                connection,
                """
                SELECT
                  rank, student_no, done_count, correct_count,
                  accuracy, avg_seconds, score
                FROM leaderboard_daily
                WHERE snapshot_date = ? AND class_code = ? AND student_no = ?
                """,
                (snapshot_date, normalized_class_code, me_student_no),
            )
            if me_row is not None:
                me = _public_item(database, me_row, None)
                me.pop("is_me")

    return {
        "snapshot_date": snapshot_date,
        "computed_at": database.row_value(summary, "computed_at"),
        "total_students": int(database.row_value(summary, "total_students") or 0),
        "items": [
            _public_item(database, row, me_student_no) for row in item_rows
        ],
        "me": me,
    }
