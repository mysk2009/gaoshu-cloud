from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sys
import tempfile
import time

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cloud.config import Settings
from cloud.db import Database
from cloud.main import create_app
from cloud.routes_leaderboard import rebuild_leaderboard
from cloud.schema import ensure_schema


CLASS_CODE = "LB1"
ADMIN_TOKEN = "leaderboard-test-admin"


def _at(day: date, hour: int, minute: int = 0) -> str:
    return datetime.combine(day, datetime.min.time()).replace(
        hour=hour, minute=minute
    ).isoformat(timespec="seconds")


def _seed(database: Database, day: date) -> None:
    yesterday = (day - timedelta(days=1)).isoformat()
    rows = [
        ("d-a1", "a1", CLASS_CODE, "S1", "Q1", 0, 20, _at(day, 8), _at(day, 8)),
        ("d-a2", "a2", CLASS_CODE, "S1", "Q1", 1, 60, _at(day, 9), _at(day, 9)),
        ("d-a3", "a3", CLASS_CODE, "S1", "Q2", 1, 30, _at(day, 10), _at(day, 10)),
        ("d-a4", "a4", CLASS_CODE, "S1", "OLD", 1, 10, yesterday, yesterday),
        ("d-b1", "b1", CLASS_CODE, "S2", "Q1", 1, 0, None, _at(day, 8)),
        ("d-c1", "c1", CLASS_CODE, "S3", "Q1", 0, 300, _at(day, 8), _at(day, 8)),
        ("d-d1", "d1", CLASS_CODE, "S4", "Q1", 1, 600, _at(day, 8), _at(day, 8)),
        ("d-e1", "e1", CLASS_CODE, "S5", "Q1", 1, 100, _at(day, 8), _at(day, 8)),
        ("d-e2", "e2", CLASS_CODE, "S5", "Q1", 0, 50, _at(day, 9), _at(day, 9)),
        ("d-x1", "x1", " ", "S6", "Q1", 1, 10, _at(day, 8), _at(day, 8)),
        ("d-x2", "x2", CLASS_CODE, "", "Q1", 1, 10, _at(day, 8), _at(day, 8)),
        ("d-x3", "x3", CLASS_CODE, "S7", " ", 1, 10, _at(day, 8), _at(day, 8)),
    ]
    with database.transaction() as connection:
        for row in rows:
            database.execute(
                connection,
                """
                INSERT INTO attempts_cloud
                  (device_uuid, attempt_id, class_code, student_no, qid,
                   correct, use_sec, error_type, ts, received_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                row,
            )


def _assert_ranking(client: TestClient) -> dict:
    response = client.get(
        "/api/leaderboard",
        params={"class_code": CLASS_CODE, "limit": 2, "student_no": "S4"},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert [item["student_no"] for item in payload["items"]] == ["S1", "S2"]
    assert payload["items"][0] == {
        "rank": 1,
        "student_no": "S1",
        "done_count": 2,
        "correct_count": 2,
        "accuracy": 1.0,
        "avg_seconds": 45.0,
        "score": 2.1,
        "is_me": False,
    }
    assert payload["items"][1]["student_no"] == "S2"
    assert payload["items"][1]["avg_seconds"] == 0.0
    assert payload["total_students"] == 5
    assert payload["me"]["student_no"] == "S4"
    assert payload["me"]["rank"] == 5
    assert "device_uuid" not in json.dumps(payload)

    full = client.get(
        "/api/leaderboard",
        params={"class_code": CLASS_CODE, "limit": 100, "student_no": "S1"},
    ).json()
    assert [item["student_no"] for item in full["items"]] == [
        "S1",
        "S2",
        "S3",
        "S5",
        "S4",
    ]
    assert full["items"][0]["is_me"] is True
    assert full["items"][3]["done_count"] == 1
    assert full["items"][3]["correct_count"] == 0
    assert full["items"][3]["avg_seconds"] == 100.0
    return payload


def main() -> None:
    day = date.today()
    with tempfile.TemporaryDirectory(prefix="leaderboard-acceptance-") as tmp:
        db_path = Path(tmp) / "leaderboard.db"
        db_url = f"sqlite:///{db_path.as_posix()}"
        database = Database(db_url)
        ensure_schema(database)
        _seed(database, day)

        with database.connection() as connection:
            attempt_columns = [
                database.row_value(row, "name")
                for row in connection.execute(
                    "PRAGMA table_info(attempts_cloud)"
                ).fetchall()
            ]
            leaderboard_columns = [
                database.row_value(row, "name")
                for row in connection.execute(
                    "PRAGMA table_info(leaderboard_daily)"
                ).fetchall()
            ]
            indexes = [
                database.row_value(row, "name")
                for row in connection.execute(
                    "PRAGMA index_list(leaderboard_daily)"
                ).fetchall()
            ]
            attempt_indexes = [
                database.row_value(row, "name")
                for row in connection.execute(
                    "PRAGMA index_list(attempts_cloud)"
                ).fetchall()
            ]

        first = rebuild_leaderboard(database, day)
        with database.transaction() as connection:
            database.execute(
                connection,
                """
                INSERT INTO leaderboard_daily
                  (snapshot_date, class_code, student_no, done_count,
                   correct_count, accuracy, avg_seconds, score, rank,
                   computed_at)
                VALUES (?, ?, ?, 9, 9, 1.0, 1.0, 99.0, 99, ?)
                """,
                (day.isoformat(), CLASS_CODE, "STALE", _at(day, 7)),
            )
        second = rebuild_leaderboard(database, day)
        assert first["rows"] == 5
        assert second["rows"] == 5
        with database.connection() as connection:
            stale_count = int(
                database.row_value(
                    database.fetchone(
                        connection,
                        """
                        SELECT COUNT(*) AS total
                        FROM leaderboard_daily
                        WHERE snapshot_date = ? AND student_no = 'STALE'
                        """,
                        (day.isoformat(),),
                    ),
                    "total",
                )
            )
        assert stale_count == 0

        settings = Settings(
            db_url=db_url,
            admin_token=ADMIN_TOKEN,
            teacher_password="unused",
            secret_key="leaderboard-test-secret",
        )
        app = create_app(settings)
        with TestClient(app) as client:
            missing_class = client.get("/api/leaderboard")
            assert missing_class.status_code == 400, missing_class.text
            assert missing_class.json()["detail"] == "请先加入班级。"

            empty = client.get(
                "/api/leaderboard",
                params={"class_code": "NO-SNAPSHOT"},
            )
            assert empty.status_code == 200, empty.text
            assert empty.json() == {
                "snapshot_date": None,
                "computed_at": None,
                "total_students": 0,
                "items": [],
                "me": None,
            }

            started_at = time.perf_counter()
            ranking = _assert_ranking(client)
            response_ms = round((time.perf_counter() - started_at) * 1000.0, 2)
            ranking_limit_5 = client.get(
                "/api/leaderboard",
                params={
                    "class_code": CLASS_CODE,
                    "limit": 5,
                    "student_no": "S4",
                },
            ).json()

            unauthorized = client.post("/api/admin/leaderboard/rebuild")
            assert unauthorized.status_code == 401, unauthorized.text
            rebuilt = client.post(
                "/api/admin/leaderboard/rebuild",
                headers={"X-Admin-Token": ADMIN_TOKEN},
            )
            assert rebuilt.status_code == 200, rebuilt.text
            assert rebuilt.json()["rows"] == 5

        auto_db_path = Path(tmp) / "leaderboard-auto.db"
        auto_settings = Settings(
            db_url=f"sqlite:///{auto_db_path.as_posix()}",
            admin_token=ADMIN_TOKEN,
            teacher_password="unused",
            secret_key="leaderboard-auto-test-secret",
        )
        auto_database = Database(auto_settings.db_url)
        ensure_schema(auto_database)
        _seed(auto_database, day)
        auto_app = create_app(auto_settings)
        with TestClient(auto_app) as client:
            deadline = time.monotonic() + 2.0
            bootstrap = None
            while time.monotonic() < deadline:
                bootstrap = client.get(
                    "/api/leaderboard",
                    params={"class_code": CLASS_CODE},
                )
                if (
                    bootstrap.status_code == 200
                    and bootstrap.json()["total_students"] == 5
                ):
                    break
                time.sleep(0.02)
        assert bootstrap is not None and bootstrap.status_code == 200
        assert bootstrap.json()["total_students"] == 5

    print(
        json.dumps(
            {
                "attempts_cloud_columns": attempt_columns,
                "leaderboard_daily_columns": leaderboard_columns,
                "leaderboard_indexes": indexes,
                "attempts_cloud_indexes": attempt_indexes,
                "rebuild": second,
                "ranking": ranking,
                "ranking_limit_5": ranking_limit_5,
                "missing_class_status": missing_class.status_code,
                "missing_class_detail": missing_class.json()["detail"],
                "empty_snapshot": empty.json(),
                "startup_bootstrap_total_students": bootstrap.json()[
                    "total_students"
                ],
                "local_response_ms": response_ms,
                "admin_unauthorized_status": unauthorized.status_code,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
