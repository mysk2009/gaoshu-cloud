from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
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
from cloud.routes_leaderboard import _device_key, rebuild_leaderboard
from cloud.schema import ensure_schema


CLASS_A = "LB1"
CLASS_B = "LB2"
ADMIN_TOKEN = "leaderboard-test-admin"
ALPHA = "device-alpha-1111"
BETA = "device-beta-a1b2"
GAMMA = "device-gamma-c3d4"
DELTA = "device-delta-e5f6"


def _at(day: date, hour: int, minute: int = 0) -> str:
    return datetime.combine(day, datetime.min.time()).replace(
        hour=hour,
        minute=minute,
    ).isoformat(timespec="seconds")


def _seed(database: Database, day: date) -> None:
    devices = [
        (ALPHA, CLASS_A, "小明", "26320150044", "王小明", _at(day, 10)),
        (BETA, CLASS_A, "", None, "张三丰", _at(day, 10)),
        (GAMMA, CLASS_A, "   ", None, "", _at(day, 10)),
        (DELTA, CLASS_A, "小红", "26320150044", "李小红", _at(day, 10)),
    ]
    attempts = [
        (ALPHA, "a1", CLASS_A, "26320150044", "Q1", 0, 90, _at(day, 8)),
        (ALPHA, "a2", CLASS_A, "26320150044", "Q1", 1, 30, _at(day, 9)),
        (ALPHA, "a3", CLASS_A, "26320150044", "Q2", 1, 20, _at(day, 10)),
        (ALPHA, "a4", CLASS_B, "26320150044", "Q3", 1, 10, _at(day, 11)),
        (BETA, "b1", CLASS_A, None, "Q1", 1, 15, _at(day, 9)),
        (GAMMA, "g1", CLASS_A, None, "Q1", 1, 25, _at(day, 9)),
        (DELTA, "d1", CLASS_A, "26320150044", "Q1", 1, 35, _at(day, 9)),
    ]
    with database.transaction() as connection:
        for row in devices:
            database.execute(
                connection,
                """
                INSERT INTO devices
                  (device_uuid, class_code, nickname, student_no,
                   real_name, verified_at, attempts, first_at, last_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (*row, row[-1], row[-1]),
            )
        for row in attempts:
            database.execute(
                connection,
                """
                INSERT INTO attempts_cloud
                  (device_uuid, attempt_id, class_code, student_no, qid,
                   correct, use_sec, error_type, ts, received_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (*row, row[-1]),
            )


def _items_by_name(payload: dict, display_name: str) -> list[dict]:
    return [
        item
        for item in payload["items"]
        if item["display_name"] == display_name
    ]


def _assert_public_payload(payload: dict, forbidden: tuple[str, ...]) -> None:
    serialized = json.dumps(payload, ensure_ascii=False)

    def walk(value: object) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                assert key not in {
                    "student_no",
                    "real_name",
                    "device_uuid",
                    "device_key",
                }, (key, payload)
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(payload)
    for value in forbidden:
        assert value not in serialized, (value, payload)


def _assert_responses(client: TestClient) -> dict:
    global_response = client.get(
        "/api/leaderboard",
        params={"limit": 100, "device_uuid": ALPHA},
    )
    assert global_response.status_code == 200, global_response.text
    global_payload = global_response.json()
    _assert_public_payload(
        global_payload,
        (ALPHA, BETA, GAMMA, DELTA, "26320150044", "张三丰", "王小明"),
    )
    assert global_payload["scope"] == "global"
    assert global_payload["total_students"] == 4

    alpha_items = _items_by_name(global_payload, "小明")
    assert len(alpha_items) == 1
    alpha = alpha_items[0]
    assert alpha["done_count"] == 3
    assert alpha["correct_count"] == 3
    assert alpha["is_me"] is True
    assert global_payload["me"]["display_name"] == "小明"
    assert "is_me" not in global_payload["me"]

    masked_items = _items_by_name(global_payload, "张*")
    assert len(masked_items) == 1

    generated_items = _items_by_name(global_payload, "同学c3d4")
    assert len(generated_items) == 1

    same_student_devices = [
        item
        for item in global_payload["items"]
        if item["display_name"] in {"小明", "小红"}
    ]
    assert len(same_student_devices) == 2

    alpha_key = _device_key(ALPHA)
    by_key = client.get(
        "/api/leaderboard",
        params={"limit": 100, "device_key": alpha_key.upper()},
    )
    assert by_key.status_code == 200, by_key.text
    by_key_payload = by_key.json()
    _assert_public_payload(by_key_payload, (ALPHA, "26320150044"))
    assert _items_by_name(by_key_payload, "小明")[0]["is_me"] is True

    class_response = client.get(
        "/api/leaderboard",
        params={
            "class_code": CLASS_A,
            "limit": 100,
            "device_uuid": GAMMA,
        },
    )
    assert class_response.status_code == 200, class_response.text
    class_payload = class_response.json()
    _assert_public_payload(
        class_payload,
        (ALPHA, BETA, GAMMA, DELTA, "26320150044", "张三丰"),
    )
    assert class_payload["scope"] == "class"
    assert class_payload["class_code"] == CLASS_A
    assert class_payload["total_students"] == 4
    class_alpha = _items_by_name(class_payload, "小明")[0]
    assert class_alpha["done_count"] == 2
    assert class_alpha["correct_count"] == 2
    class_gamma = _items_by_name(class_payload, "同学c3d4")[0]
    assert class_gamma["is_me"] is True

    class_b = client.get(
        "/api/leaderboard",
        params={"class_code": CLASS_B, "limit": 100},
    )
    assert class_b.status_code == 200, class_b.text
    class_b_payload = class_b.json()
    _assert_public_payload(class_b_payload, (ALPHA, "26320150044", "王小明"))
    assert class_b_payload["total_students"] == 1
    assert class_b_payload["items"][0]["display_name"] == "小明"

    return {
        "global": global_payload,
        "class_a": class_payload,
        "class_b": class_b_payload,
        "masked_name": masked_items[0],
        "generated_name": generated_items[0],
        "same_student_separate_devices": same_student_devices,
        "device_key_identity": by_key_payload["me"],
    }


def _check_storage(database: Database) -> dict:
    with database.connection() as connection:
        columns = [
            database.row_value(row, "name")
            for row in connection.execute(
                "PRAGMA table_info(leaderboard_v2)"
            ).fetchall()
        ]
        rows = database.fetchall(
            connection,
            """
            SELECT snapshot_date, window_label, scope, class_code,
                   device_key, display_name
            FROM leaderboard_v2
            ORDER BY scope, class_code, rank
            """,
        )
    serialized = json.dumps(
        [
            {key: database.row_value(row, key) for key in (
                "snapshot_date",
                "window_label",
                "scope",
                "class_code",
                "device_key",
                "display_name",
            )}
            for row in rows
        ],
        ensure_ascii=False,
    )
    assert "student_no" not in columns
    assert "device_uuid" not in columns
    assert "real_name" not in columns
    assert ALPHA not in serialized
    assert "26320150044" not in serialized
    assert "张三丰" not in serialized
    assert all(
        re.fullmatch(r"[0-9a-f]{16}", str(database.row_value(row, "device_key")))
        for row in rows
    )
    return {
        "columns": columns,
        "rows": [
            {
                "scope": database.row_value(row, "scope"),
                "class_code": database.row_value(row, "class_code"),
                "device_key": database.row_value(row, "device_key"),
                "display_name": database.row_value(row, "display_name"),
            }
            for row in rows
        ],
    }


def _check_old_tables_preserved(tmp: str) -> dict:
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
            CREATE TABLE leaderboard_snapshot (
              snapshot_date TEXT NOT NULL,
              window_label  TEXT NOT NULL,
              scope         TEXT NOT NULL,
              class_code    TEXT NOT NULL,
              student_no    TEXT NOT NULL,
              done_count    INTEGER NOT NULL,
              correct_count INTEGER NOT NULL,
              accuracy      REAL NOT NULL,
              avg_seconds   REAL NOT NULL,
              score         REAL NOT NULL,
              rank          INTEGER NOT NULL,
              computed_at   TEXT NOT NULL,
              PRIMARY KEY (
                snapshot_date, window_label, scope, class_code, student_no
              )
            )
            """
        )
        connection.execute(
            """
            INSERT INTO leaderboard_snapshot
              (snapshot_date, window_label, scope, class_code, student_no,
               done_count, correct_count, accuracy, avg_seconds, score,
               rank, computed_at)
            VALUES (
              '2026-12-04', 'all', 'class', 'OLD', 'OLD-STUDENT',
              1, 1, 1.0, 1.0, 1.2, 1, 'legacy'
            )
            """
        )

    ensure_schema(old_database)
    with old_database.connection() as connection:
        daily_columns = [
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
        v2_columns = [
            old_database.row_value(row, "name")
            for row in connection.execute(
                "PRAGMA table_info(leaderboard_v2)"
            ).fetchall()
        ]
        old_row = old_database.fetchone(
            connection,
            """
            SELECT student_no FROM leaderboard_snapshot
            WHERE snapshot_date = '2026-12-04'
            """,
        )
    assert "student_no" in daily_columns
    assert "student_no" in snapshot_columns
    assert "device_key" in v2_columns
    assert old_database.row_value(old_row, "student_no") == "OLD-STUDENT"
    return {
        "daily_columns": daily_columns,
        "snapshot_columns": snapshot_columns,
        "v2_columns": v2_columns,
        "legacy_row_student_no": old_database.row_value(old_row, "student_no"),
    }


def _check_empty_database(tmp: str) -> dict:
    empty_path = Path(tmp) / "empty-leaderboard.db"
    empty_database = Database(f"sqlite:///{empty_path.as_posix()}")
    ensure_schema(empty_database)
    result = rebuild_leaderboard(empty_database, date.today())
    assert result["rows"] == 0
    assert result["class_rows"] == 0
    assert result["global_rows"] == 0

    settings = Settings(
        db_url=empty_database.db_url,
        admin_token=ADMIN_TOKEN,
        teacher_password="unused",
        secret_key="leaderboard-empty-test-secret",
    )
    with TestClient(create_app(settings)) as client:
        global_payload = client.get("/api/leaderboard").json()
        class_payload = client.get(
            "/api/leaderboard",
            params={"class_code": "NO-DATA"},
        ).json()
    assert global_payload["items"] == []
    assert class_payload["items"] == []
    return {
        "rebuild": result,
        "global": global_payload,
        "class": class_payload,
    }


def main() -> None:
    day = date.today()
    with tempfile.TemporaryDirectory(prefix="leaderboard-v2-") as tmp:
        db_path = Path(tmp) / "leaderboard.db"
        db_url = f"sqlite:///{db_path.as_posix()}"
        database = Database(db_url)
        ensure_schema(database)
        _seed(database, day)

        started_at = time.perf_counter()
        rebuilt = rebuild_leaderboard(database, day)
        elapsed_from_script = round(
            (time.perf_counter() - started_at) * 1000.0,
            2,
        )
        assert rebuilt["rows"] == 9
        assert rebuilt["class_rows"] == 5
        assert rebuilt["global_rows"] == 4
        assert rebuilt["sample"][0]["display_name"] == "小明"
        assert "student_no" not in rebuilt["sample"][0]

        seven_day = rebuild_leaderboard(
            database,
            day - timedelta(days=10),
            since_days=7,
        )
        assert seven_day["rows"] == 0

        storage = _check_storage(database)
        settings = Settings(
            db_url=db_url,
            admin_token=ADMIN_TOKEN,
            teacher_password="unused",
            secret_key="leaderboard-test-secret",
        )
        with TestClient(create_app(settings)) as client:
            responses = _assert_responses(client)
            unauthorized = client.post("/api/admin/leaderboard/rebuild")
            assert unauthorized.status_code == 401, unauthorized.text
            admin_rebuild = client.post(
                "/api/admin/leaderboard/rebuild",
                headers={"X-Admin-Token": ADMIN_TOKEN},
            )
            assert admin_rebuild.status_code == 200, admin_rebuild.text

        empty = _check_empty_database(tmp)
        old_tables = _check_old_tables_preserved(tmp)

    result = {
        "rebuild": {
            **rebuilt,
            "outer_elapsed_ms": elapsed_from_script,
        },
        "seven_day_empty": seven_day,
        "storage": storage,
        "responses": responses,
        "admin_rebuild_status": admin_rebuild.status_code,
        "empty_data": empty,
        "old_tables_preserved": old_tables,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
