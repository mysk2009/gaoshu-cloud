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


CLASS_A = "LB1"
CLASS_B = "LB2"
ADMIN_TOKEN = "leaderboard-test-admin"


def _at(day: date, hour: int, minute: int = 0) -> str:
    return datetime.combine(day, datetime.min.time()).replace(
        hour=hour,
        minute=minute,
    ).isoformat(timespec="seconds")


def _seed(database: Database, day: date) -> None:
    old_day = (day - timedelta(days=10)).isoformat()
    rows = [
        ("d-a1", "a1", CLASS_A, "S1", "Q1", 0, 20, _at(day, 8)),
        ("d-a2", "a2", CLASS_A, "S1", "Q1", 1, 60, _at(day, 9)),
        ("d-a3", "a3", CLASS_A, "S1", "Q2", 1, 30, _at(day, 10)),
        ("d-a4", "a4", CLASS_A, "S1", "OLD", 1, 10, old_day),
        ("d-b1", "b1", CLASS_A, "S2", "Q1", 1, 0, _at(day, 8)),
        ("d-c1", "c1", CLASS_A, "S3", "Q1", 0, 300, _at(day, 8)),
        ("d-d1", "d1", CLASS_A, "S4", "Q1", 1, 600, _at(day, 8)),
        ("d-e1", "e1", CLASS_A, "S5", "Q1", 1, 100, _at(day, 8)),
        ("d-e2", "e2", CLASS_A, "S5", "Q1", 0, 50, _at(day, 9)),
        # Same student, same qid, another class: global must keep one S1 row.
        ("d-f1", "f1", CLASS_B, "S1", "Q1", 1, 15, _at(day, 11)),
        # Blank class is excluded from class boards but included globally.
        ("d-g1", "g1", " ", "S8", "Q1", 1, 10, _at(day, 8)),
        # Old records without student_no use the device prefix as identity.
        ("dev-aa-0001", "via1", CLASS_A, None, "QV", 1, 10, _at(day, 8)),
        ("dev-aa-0002", "via2", CLASS_A, None, "QW", 1, 20, _at(day, 8)),
        ("dev-bb-0001", "vib1", CLASS_B, "", "QV", 1, 30, _at(day, 8)),
    ]
    with database.transaction() as connection:
        for device_uuid, attempt_id, class_code, student_no, qid, correct, use_sec, event_at in rows:
            database.execute(
                connection,
                """
                INSERT INTO attempts_cloud
                  (device_uuid, attempt_id, class_code, student_no, qid,
                   correct, use_sec, error_type, ts, received_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (
                    device_uuid,
                    attempt_id,
                    class_code,
                    student_no,
                    qid,
                    correct,
                    use_sec,
                    event_at,
                    event_at,
                ),
            )


def _item_by_student(payload: dict, student_no: str) -> dict:
    matches = [
        item for item in payload["items"] if item["student_no"] == student_no
    ]
    assert len(matches) == 1, (student_no, payload)
    return matches[0]


def _assert_class_unchanged(client: TestClient) -> dict:
    response = client.get(
        "/api/leaderboard",
        params={"class_code": CLASS_A, "limit": 100, "student_no": "S4"},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["scope"] == "class"
    assert payload["class_code"] == CLASS_A
    assert [item["student_no"] for item in payload["items"]] == [
        "S1",
        "S2",
        "S3",
        "S5",
        "S4",
    ]
    assert payload["total_students"] == 5
    assert payload["items"][0] == {
        "rank": 1,
        "student_no": "S1",
        "done_count": 3,
        "correct_count": 3,
        "accuracy": 1.0,
        "avg_seconds": 33.3,
        "score": 3.38,
        "is_me": False,
    }
    assert _item_by_student(payload, "S4")["rank"] == 5
    assert payload["me"]["student_no"] == "S4"
    assert payload["me"]["rank"] == 5
    assert "device_uuid" not in json.dumps(payload)

    class_b = client.get(
        "/api/leaderboard",
        params={"class_code": CLASS_B, "limit": 100},
    ).json()
    assert class_b["scope"] == "class"
    assert class_b["class_code"] == CLASS_B
    assert [item["student_no"] for item in class_b["items"]] == ["S1"]
    assert class_b["items"][0]["avg_seconds"] == 15.0
    return payload


def _assert_global(client: TestClient) -> tuple[dict, dict]:
    response = client.get(
        "/api/leaderboard",
        params={"limit": 100, "student_no": "S1"},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["scope"] == "global"
    assert payload["class_code"] is None
    assert payload["total_students"] == 8
    assert {item["student_no"] for item in payload["items"]} == {
        "访客-dev-aa",
        "S1",
        "S2",
        "S8",
        "访客-dev-bb",
        "S3",
        "S5",
        "S4",
    }

    s1 = _item_by_student(payload, "S1")
    assert s1 == {
        "rank": 1,
        "student_no": "S1",
        "done_count": 3,
        "correct_count": 3,
        "accuracy": 1.0,
        "avg_seconds": 28.8,
        "score": 3.41,
        "is_me": True,
    }
    assert payload["me"]["student_no"] == "S1"
    assert payload["me"]["rank"] == 1

    visitor_a = _item_by_student(payload, "访客-dev-aa")
    assert visitor_a["done_count"] == 2
    assert visitor_a["correct_count"] == 2
    visitor_b = _item_by_student(payload, "访客-dev-bb")
    assert visitor_b["done_count"] == 1
    assert "dev-aa-0001" not in json.dumps(payload)

    class_a = client.get(
        "/api/leaderboard",
        params={"class_code": CLASS_A, "limit": 100},
    ).json()
    s1_class_a = _item_by_student(class_a, "S1")
    cross_class_evidence = {
        "class_a_s1": s1_class_a,
        "class_b_s1": client.get(
            "/api/leaderboard",
            params={"class_code": CLASS_B, "limit": 100},
        ).json()["items"][0],
        "global_s1": s1,
        "global_s1_row_count": sum(
            item["student_no"] == "S1" for item in payload["items"]
        ),
    }
    return payload, cross_class_evidence


def _check_old_table_migration(tmp: str) -> dict:
    old_db_path = Path(tmp) / "old-leaderboard.db"
    old_database = Database(f"sqlite:///{old_db_path.as_posix()}")
    with old_database.transaction() as connection:
        connection.execute(
            """
            CREATE TABLE leaderboard_daily (
              snapshot_date TEXT NOT NULL,
              class_code    TEXT NOT NULL,
              student_no    TEXT NOT NULL,
              done_count    INTEGER NOT NULL,
              correct_count INTEGER NOT NULL,
              accuracy      REAL NOT NULL,
              avg_seconds   REAL NOT NULL,
              score         REAL NOT NULL,
              rank          INTEGER NOT NULL,
              computed_at   TEXT NOT NULL,
              PRIMARY KEY (snapshot_date, class_code, student_no)
            )
            """
        )
        connection.execute(
            """
            INSERT INTO leaderboard_daily
              (snapshot_date, class_code, student_no, done_count,
               correct_count, accuracy, avg_seconds, score, rank, computed_at)
            VALUES ('2026-12-04', 'OLD', 'S1', 1, 1, 1.0, 1.0, 1.2, 1, 'x')
            """
        )

    ensure_schema(old_database)
    with old_database.connection() as connection:
        columns = [
            old_database.row_value(row, "name")
            for row in connection.execute(
                "PRAGMA table_info(leaderboard_daily)"
            ).fetchall()
        ]
        snapshot_columns = [
            old_database.row_value(row, "name")
            for row in connection.execute(
                "PRAGMA table_info(leaderboard_snapshot)"
            ).fetchall()
        ]
        old_row = old_database.fetchone(
            connection,
            """
            SELECT scope, class_code FROM leaderboard_daily
            WHERE snapshot_date = '2026-12-04' AND student_no = 'S1'
            """,
        )
    return {
        "scope_column_added": "scope" in columns,
        "snapshot_table_created": bool(snapshot_columns),
        "snapshot_has_window_label": "window_label" in snapshot_columns,
        "old_row_scope": old_database.row_value(old_row, "scope"),
        "old_row_class_code": old_database.row_value(old_row, "class_code"),
    }


def _check_empty_database(tmp: str) -> dict:
    empty_db_path = Path(tmp) / "empty-leaderboard.db"
    empty_database = Database(f"sqlite:///{empty_db_path.as_posix()}")
    ensure_schema(empty_database)
    empty_result = rebuild_leaderboard(empty_database, date.today())
    assert empty_result["rows"] == 0
    assert empty_result["class_rows"] == 0
    assert empty_result["global_rows"] == 0

    empty_settings = Settings(
        db_url=empty_database.db_url,
        admin_token=ADMIN_TOKEN,
        teacher_password="unused",
        secret_key="leaderboard-empty-test-secret",
    )
    empty_app = create_app(empty_settings)
    with TestClient(empty_app) as client:
        global_response = client.get("/api/leaderboard")
        class_response = client.get(
            "/api/leaderboard",
            params={"class_code": "NO-DATA"},
        )
    assert global_response.status_code == 200, global_response.text
    assert class_response.status_code == 200, class_response.text
    global_payload = global_response.json()
    class_payload = class_response.json()
    assert global_payload["scope"] == "global"
    assert global_payload["items"] == []
    assert class_payload["scope"] == "class"
    assert class_payload["items"] == []
    return {
        "empty_rebuild": empty_result,
        "empty_global": global_payload,
        "empty_class": class_payload,
    }


def main() -> None:
    assert len(ADMIN_TOKEN) == 22
    day = date.today()
    with tempfile.TemporaryDirectory(prefix="leaderboard-global-") as tmp:
        db_path = Path(tmp) / "leaderboard.db"
        db_url = f"sqlite:///{db_path.as_posix()}"
        database = Database(db_url)
        ensure_schema(database)
        _seed(database, day)

        with database.connection() as connection:
            leaderboard_columns = [
                database.row_value(row, "name")
                for row in connection.execute(
                    "PRAGMA table_info(leaderboard_snapshot)"
                ).fetchall()
            ]
            leaderboard_indexes = [
                database.row_value(row, "name")
                for row in connection.execute(
                    "PRAGMA index_list(leaderboard_snapshot)"
                ).fetchall()
            ]

        first = rebuild_leaderboard(database, day)
        seven_day = rebuild_leaderboard(database, day, since_days=7)
        with database.transaction() as connection:
            database.execute(
                connection,
                """
                INSERT INTO leaderboard_snapshot
                  (snapshot_date, window_label, scope, class_code, student_no,
                   done_count, correct_count, accuracy, avg_seconds,
                   score, rank, computed_at)
                VALUES (
                  ?, 'all', 'class', ?, 'STALE',
                  9, 9, 1.0, 1.0, 99.0, 99, ?
                )
                """,
                (day.isoformat(), CLASS_A, _at(day, 7)),
            )
        second = rebuild_leaderboard(database, day)
        assert first["rows"] == 14
        assert first["class_rows"] == 6
        assert first["global_rows"] == 8
        assert first["window_label"] == "all"
        assert first["sample"][0]["student_no"] == "S1"
        assert second["rows"] == 14
        assert seven_day["window_label"] == "7d"
        assert seven_day["rows"] == 14

        with database.connection() as connection:
            stale = database.fetchone(
                connection,
                """
                SELECT COUNT(*) AS total
                FROM leaderboard_snapshot
                WHERE snapshot_date = ? AND window_label = 'all'
                  AND student_no = 'STALE'
                """,
                (day.isoformat(),),
            )
            snapshot_counts = database.fetchall(
                connection,
                """
                SELECT window_label, scope, class_code, COUNT(*) AS total
                FROM leaderboard_snapshot
                WHERE snapshot_date = ?
                GROUP BY window_label, scope, class_code
                ORDER BY window_label, scope, class_code
                """,
                (day.isoformat(),),
            )
        assert int(database.row_value(stale, "total")) == 0

        settings = Settings(
            db_url=db_url,
            admin_token=ADMIN_TOKEN,
            teacher_password="unused",
            secret_key="leaderboard-test-secret",
        )
        app = create_app(settings)
        with TestClient(app) as client:
            class_payload = _assert_class_unchanged(client)
            started_at = time.perf_counter()
            global_payload, cross_class_evidence = _assert_global(client)
            response_ms = round((time.perf_counter() - started_at) * 1000.0, 2)
            recent_response = client.get(
                "/api/leaderboard",
                params={"since_days": 7, "limit": 5, "student_no": "S1"},
            )
            assert recent_response.status_code == 200, recent_response.text
            recent_payload = recent_response.json()
            assert recent_payload["window_label"] == "7d"
            recent_s1 = _item_by_student(recent_payload, "S1")
            assert recent_s1["done_count"] == 2
            assert recent_s1["correct_count"] == 2

            unauthorized = client.post("/api/admin/leaderboard/rebuild")
            assert unauthorized.status_code == 401, unauthorized.text
            rebuilt = client.post(
                "/api/admin/leaderboard/rebuild",
                headers={"X-Admin-Token": ADMIN_TOKEN},
            )
            assert rebuilt.status_code == 200, rebuilt.text
            assert rebuilt.json()["rows"] == 14

        empty_evidence = _check_empty_database(tmp)
        migration_evidence = _check_old_table_migration(tmp)

    result = {
        "schema": {
            "leaderboard_columns": leaderboard_columns,
            "leaderboard_indexes": leaderboard_indexes,
            "snapshot_counts": [
                {
                    "window_label": database.row_value(row, "window_label"),
                    "scope": database.row_value(row, "scope"),
                    "class_code": database.row_value(row, "class_code"),
                    "total": int(database.row_value(row, "total")),
                }
                for row in snapshot_counts
            ],
        },
        "rebuild": {
            "first": first,
            "seven_day": seven_day,
            "second": second,
            "elapsed_ms": second["elapsed_ms"],
        },
        "class_response": class_payload,
        "global_response": global_payload,
        "recent_response": recent_payload,
        "cross_class_merge": cross_class_evidence,
        "visitors": [
            item
            for item in global_payload["items"]
            if item["student_no"].startswith("访客-")
        ],
        "empty_data": empty_evidence,
        "old_table_migration": migration_evidence,
        "admin_rebuild": {
            "token_length": len(ADMIN_TOKEN),
            "unauthorized_status": unauthorized.status_code,
            "authorized_status": rebuilt.status_code,
            "response": rebuilt.json(),
        },
        "local_response_ms": response_ms,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
