from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("CLOUD_DB_URL", "sqlite:///:memory:")
os.environ.setdefault("CLOUD_SECRET_KEY", "teacher-account-test-signing-key")

from cloud.config import Settings
from cloud.main import create_app


ADMIN_SECRET = "teacher-account-admin-secret"
NICKNAME = "王老师"
PASSWORD = "CorrectPassword123"


def emit(label: str, status_code: int, payload: Any) -> None:
    print(
        f"[{label}] status={status_code} "
        f"{json.dumps(payload, ensure_ascii=False)}"
    )


def request(
    client: TestClient,
    label: str,
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    response = client.request(method, path, json=json_body, headers=headers)
    body = response.json()
    emit(label, response.status_code, body)
    return response.status_code, body


def make_settings(db_path: Path, admin_secret: str) -> Settings:
    return Settings(
        db_url=f"sqlite:///{db_path.as_posix()}",
        admin_token="legacy-admin-token",
        teacher_password="legacy-teacher-password",
        secret_key="teacher-account-test-signing-key",
        admin_secret=admin_secret,
    )


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix="teacher-accounts-") as temp_dir:
        db_path = Path(temp_dir) / "accounts.db"

        unconfigured_app = create_app(make_settings(db_path, ""))
        with TestClient(unconfigured_app) as client:
            request(
                client,
                "admin-secret-unconfigured",
                "GET",
                "/api/admin/teacher-accounts",
            )

        app = create_app(make_settings(db_path, ADMIN_SECRET))
        admin_headers = {"X-Admin-Secret": ADMIN_SECRET}
        with TestClient(app) as client:
            status, created = request(
                client,
                "create",
                "POST",
                "/api/admin/teacher-accounts",
                json_body={"nickname": NICKNAME, "password": PASSWORD},
                headers=admin_headers,
            )
            assert status == 201, created
            account_id = created["teacher"]["id"]

            with closing(sqlite3.connect(db_path)) as connection:
                stored_hash = connection.execute(
                    """
                    SELECT password_hash
                    FROM teacher_accounts
                    WHERE id = ?
                    """,
                    (account_id,),
                ).fetchone()[0]
            print(
                "[password-storage] "
                + json.dumps(
                    {
                        "plaintext_present": PASSWORD in stored_hash,
                        "algorithm": stored_hash.split("$", 1)[0],
                    },
                    ensure_ascii=False,
                )
            )
            assert PASSWORD not in stored_hash

            status, login = request(
                client,
                "login-success",
                "POST",
                "/api/teacher-accounts/login",
                json_body={"nickname": NICKNAME, "password": PASSWORD},
            )
            assert status == 200, login
            teacher_headers = {
                "Authorization": f"Bearer {login['token']}"
            }

            status, current = request(
                client,
                "token-identifies-teacher",
                "GET",
                "/api/teacher-accounts/me",
                headers=teacher_headers,
            )
            assert status == 200, current

            status, wrong_password = request(
                client,
                "login-wrong-password",
                "POST",
                "/api/teacher-accounts/login",
                json_body={"nickname": NICKNAME, "password": "WrongPassword123"},
            )
            assert status == 401, wrong_password

            status, disabled = request(
                client,
                "disable",
                "POST",
                f"/api/admin/teacher-accounts/{account_id}/disable",
                headers=admin_headers,
            )
            assert status == 200, disabled

            status, disabled_login = request(
                client,
                "login-disabled",
                "POST",
                "/api/teacher-accounts/login",
                json_body={"nickname": NICKNAME, "password": PASSWORD},
            )
            assert status == 403, disabled_login

            status, old_token = request(
                client,
                "old-token-after-disable",
                "GET",
                "/api/teacher-accounts/me",
                headers=teacher_headers,
            )
            assert status == 403, old_token

            status, listed = request(
                client,
                "list",
                "GET",
                "/api/admin/teacher-accounts",
                headers=admin_headers,
            )
            assert status == 200, listed


if __name__ == "__main__":
    main()
