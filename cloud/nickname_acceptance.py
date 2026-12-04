from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sys
import tempfile

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cloud.config import Settings
from cloud.db import Database
from cloud.main import create_app
from cloud.routes_leaderboard import _device_key, rebuild_leaderboard
from cloud.schema import ensure_schema


CLASS_CODE = "NICK01"
CLASS_SECRET = "nickname-class-secret"
ADMIN_TOKEN = "nickname-test-admin"

LEADERBOARD_DEVICES = (
    ("nick-alpha-0001", "哈尼", "S01", "学生一", 25, 18, 3.5),
    ("nick-beta-0002", "橙子", "S02", "学生二", 19, 16, 2.7),
    ("nick-gamma-0003", "牟一诚", "S03", "学生三", 22, 14, 2.9),
    ("nick-delta-0004", "文质", "S04", "学生四", 12, 11, 5.9),
    ("nick-epsilon-0005", "澄zi", "S05", "学生五", 17, 3, 4.0),
    ("nick-zeta-0006", "哈尼", "S06", "学生六", 8, 4, 11.2),
    ("nick-eta-0007", "澄梓", "S07", "学生七", 7, 4, 2.8),
    ("nick-theta-0008", "低调低调", "S08", "学生八", 8, 2, 4.0),
)


def _at(day: date, second: int) -> str:
    return datetime.combine(day, datetime.min.time()).replace(
        hour=9
    ) + timedelta(seconds=second)


def _seed_class(
    database: Database,
    class_code: str = CLASS_CODE,
    secret: str = CLASS_SECRET,
) -> None:
    with database.transaction() as connection:
        database.execute(
            connection,
            """
            INSERT INTO classes_cloud
              (class_code, class_name, teacher_name, class_admin_secret,
               class_secret, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                class_code,
                "昵称验收班",
                "测试老师",
                secret,
                secret,
                "2026-12-04T09:00:00",
            ),
        )
        for student_no, real_name in (
            ("S01", "学生一"),
            ("S02", "学生二"),
            ("S03", "学生三"),
            ("S04", "学生四"),
            ("S05", "学生五"),
            ("S06", "学生六"),
            ("S07", "学生七"),
            ("S08", "学生八"),
        ):
            database.execute(
                connection,
                """
                INSERT INTO roster_cloud
                  (class_code, student_no, real_name, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (class_code, student_no, real_name, "2026-12-04T09:00:00"),
            )


def _seed_leaderboard(database: Database, day: date) -> None:
    _seed_class(database)
    with database.transaction() as connection:
        for (
            device_uuid,
            nickname,
            student_no,
            real_name,
            done_count,
            correct_count,
            avg_seconds,
        ) in LEADERBOARD_DEVICES:
            timestamp = _at(day, 1)
            database.execute(
                connection,
                """
                INSERT INTO devices
                  (device_uuid, class_code, nickname, student_no,
                   real_name, verified_at, attempts, first_at, last_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    device_uuid,
                    CLASS_CODE,
                    nickname,
                    student_no,
                    real_name,
                    timestamp,
                    done_count,
                    timestamp,
                    timestamp,
                ),
            )
            for question_index in range(done_count):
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
                        f"{device_uuid}-attempt-{question_index}",
                        CLASS_CODE,
                        student_no,
                        f"Q{question_index}",
                        1 if question_index < correct_count else 0,
                        avg_seconds,
                        timestamp,
                        timestamp,
                    ),
                )


def _global_top(
    database: Database,
    snapshot_date: str,
    limit: int = 8,
) -> list[dict]:
    with database.connection() as connection:
        rows = database.fetchall(
            connection,
            """
            SELECT rank, device_key, display_name
            FROM leaderboard_v2
            WHERE snapshot_date = ? AND window_label = 'all'
              AND scope = 'global'
            ORDER BY rank, device_key
            LIMIT ?
            """,
            (snapshot_date, limit),
        )
    return [
        {
            "rank": int(database.row_value(row, "rank")),
            "device_key": str(database.row_value(row, "device_key")),
            "display_name": str(database.row_value(row, "display_name")),
        }
        for row in rows
    ]


def _check_leaderboard(tmp: str) -> dict:
    db_path = Path(tmp) / "leaderboard.db"
    database = Database(f"sqlite:///{db_path.as_posix()}")
    ensure_schema(database)
    day = date.today()
    _seed_leaderboard(database, day)

    with database.connection() as connection:
        original_rows = database.fetchall(
            connection,
            """
            SELECT device_uuid, nickname
            FROM devices
            WHERE TRIM(nickname) = '哈尼'
            ORDER BY device_uuid
            """,
        )
    original_nicknames = {
        str(database.row_value(row, "device_uuid")):
            database.row_value(row, "nickname")
        for row in original_rows
    }

    runs = []
    for _ in range(3):
        rebuild_leaderboard(database, day)
        runs.append(_global_top(database, day.isoformat()))
    assert runs[0] == runs[1] == runs[2]

    duplicate_uuids = (
        device_uuid
        for device_uuid, nickname, *_ in LEADERBOARD_DEVICES
        if nickname == "哈尼"
    )
    hani_devices = sorted(
        duplicate_uuids,
        key=_device_key,
    )
    expected_hani_names = {
        _device_key(device_uuid): display_name
        for device_uuid, display_name in zip(hani_devices, ("哈尼", "哈尼·B"))
    }
    actual_hani_names = {
        item["device_key"]: item["display_name"]
        for item in runs[0]
        if item["display_name"].startswith("哈尼")
    }
    assert actual_hani_names == expected_hani_names

    with database.connection() as connection:
        stored_rows = database.fetchall(
            connection,
            """
            SELECT device_uuid, nickname
            FROM devices
            WHERE TRIM(nickname) = '哈尼'
            """,
        )
    stored_nicknames = {
        str(database.row_value(row, "device_uuid")):
            database.row_value(row, "nickname")
        for row in stored_rows
    }
    assert stored_nicknames == original_nicknames
    assert all(nickname == "哈尼" for nickname in stored_nicknames.values())

    return {
        "existing_duplicates": [
            {
                "device_uuid": device_uuid,
                "nickname": nickname,
            }
            for device_uuid, nickname in original_nicknames.items()
        ],
        "display_names": runs[0],
        "rebuild_runs": runs,
        "runs_identical": runs[0] == runs[1] == runs[2],
        "raw_nicknames_unchanged": stored_nicknames,
    }


def _sync_payload(
    device_uuid: str,
    student_no: str,
    real_name: str,
    nickname: object,
    attempt_id: str,
) -> dict:
    return {
        "class_code": CLASS_CODE,
        "device_uuid": device_uuid,
        "student_no": student_no,
        "real_name": real_name,
        "nickname": nickname,
        "attempts": [
            {
                "attempt_id": attempt_id,
                "qid": "Q1",
                "correct": 1,
                "use_sec": 5,
            }
        ],
    }


def _sync(
    client: TestClient,
    device_uuid: str,
    student_no: str,
    real_name: str,
    nickname: object,
    attempt_id: str,
):
    return client.post(
        "/api/sync/receive",
        headers={"X-Class-Secret": CLASS_SECRET},
        json=_sync_payload(
            device_uuid,
            student_no,
            real_name,
            nickname,
            attempt_id,
        ),
    )


def _response_record(response) -> dict:
    return {
        "status_code": response.status_code,
        "body": response.json(),
    }


def _check_nicknames(tmp: str) -> dict:
    db_path = Path(tmp) / "sync.db"
    database = Database(f"sqlite:///{db_path.as_posix()}")
    ensure_schema(database)
    _seed_class(database)

    settings = Settings(
        db_url=database.db_url,
        admin_token=ADMIN_TOKEN,
        teacher_password="unused",
        secret_key="nickname-test-secret",
    )
    with TestClient(create_app(settings)) as client:
        first = _sync(
            client,
            "sync-device-a",
            "S01",
            "学生一",
            "哈尼",
            "a-1",
        )
        duplicate = _sync(
            client,
            "sync-device-b",
            "S02",
            "学生二",
            "哈尼",
            "b-1",
        )
        second_name = _sync(
            client,
            "sync-device-b",
            "S02",
            "学生二",
            "橙子",
            "b-2",
        )
        rename_to_used = _sync(
            client,
            "sync-device-a",
            "S01",
            "学生一",
            "橙子",
            "a-2",
        )
        trimmed = _sync(
            client,
            "sync-device-c",
            "S03",
            "学生三",
            "  小明  ",
            "c-1",
        )
        with_separator = _sync(
            client,
            "sync-device-d",
            "S04",
            "学生四",
            "哈尼·A",
            "d-1",
        )
        too_long = _sync(
            client,
            "sync-device-e",
            "S05",
            "学生五",
            "一二三四五六七八九十甲乙丙",
            "e-1",
        )
        empty = _sync(
            client,
            "sync-device-f",
            "S06",
            "学生六",
            "",
            "f-1",
        )

    assert first.status_code == 200, first.text
    assert duplicate.status_code == 409, duplicate.text
    assert second_name.status_code == 200, second_name.text
    assert rename_to_used.status_code == 409, rename_to_used.text
    assert duplicate.json()["detail"] == "这个昵称已经被用了，换一个吧"
    assert rename_to_used.json()["detail"] == "这个昵称已经被用了，换一个吧"
    assert trimmed.status_code == 200, trimmed.text
    assert with_separator.status_code == 400, with_separator.text
    assert too_long.status_code == 400, too_long.text
    assert empty.status_code == 400, empty.text

    with database.connection() as connection:
        trimmed_row = database.fetchone(
            connection,
            "SELECT nickname FROM devices WHERE device_uuid = ?",
            ("sync-device-c",),
        )
    assert database.row_value(trimmed_row, "nickname") == "小明"

    return {
        "first_device_sets_nickname": _response_record(first),
        "second_device_duplicate": _response_record(duplicate),
        "second_device_sets_own_nickname": _response_record(second_name),
        "device_a_renames_to_used_nickname": _response_record(rename_to_used),
        "trimmed_nickname": {
            **_response_record(trimmed),
            "stored_value": database.row_value(trimmed_row, "nickname"),
        },
        "separator_rejected": _response_record(with_separator),
        "too_long_rejected": _response_record(too_long),
        "empty_rejected": _response_record(empty),
    }


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="nickname-acceptance-") as tmp:
        leaderboard = _check_leaderboard(tmp)
        nicknames = _check_nicknames(tmp)
    print(
        json.dumps(
            {
                "leaderboard": leaderboard,
                "nicknames": nicknames,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
