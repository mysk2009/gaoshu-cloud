from __future__ import annotations

import hashlib
import hmac
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Request


router = APIRouter()

PASSWORD_HASH_ALGORITHM = "pbkdf2_sha256"
PASSWORD_HASH_ITERATIONS = 600_000
TEACHER_TOKEN_VERSION = "teacher-account-v1"
TEACHER_TOKEN_TTL_HOURS = 12


@dataclass(frozen=True)
class AuthenticatedTeacher:
    id: int
    nickname: str
    created_at: str


async def _json_object(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求体必须是 JSON 对象")
    return payload


def _require_admin_secret(request: Request) -> None:
    expected = request.app.state.settings.admin_secret
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="管理员接口未配置 CLOUD_ADMIN_SECRET，已拒绝访问",
        )
    provided = request.headers.get("X-Admin-Secret", "")
    if not hmac.compare_digest(
        provided.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="管理员口令不正确")


def _normalized_nickname(value: object) -> str:
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="昵称不能为空")
    nickname = unicodedata.normalize("NFKC", value).strip()
    if not nickname:
        raise HTTPException(status_code=400, detail="昵称不能为空")
    if len(nickname) > 64:
        raise HTTPException(status_code=400, detail="昵称最多 64 位")
    if any(
        unicodedata.category(character).startswith("C")
        for character in nickname
    ):
        raise HTTPException(status_code=400, detail="昵称不能包含控制字符")
    return nickname


def _new_password_hash(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise HTTPException(status_code=400, detail="密码不能为空")
    if len(value) < 8:
        raise HTTPException(status_code=400, detail="密码至少 8 位")
    if len(value) > 128:
        raise HTTPException(status_code=400, detail="密码最多 128 位")

    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        value.encode("utf-8"),
        salt,
        PASSWORD_HASH_ITERATIONS,
    )
    return (
        f"{PASSWORD_HASH_ALGORITHM}${PASSWORD_HASH_ITERATIONS}"
        f"${salt.hex()}${digest.hex()}"
    )


def _password_matches(value: object, encoded_hash: object) -> bool:
    if not isinstance(value, str) or not isinstance(encoded_hash, str):
        return False
    try:
        algorithm, iterations_text, salt_hex, digest_hex = encoded_hash.split("$")
        iterations = int(iterations_text)
        salt = bytes.fromhex(salt_hex)
        expected_digest = bytes.fromhex(digest_hex)
    except (TypeError, ValueError):
        return False
    if (
        algorithm != PASSWORD_HASH_ALGORITHM
        or iterations < 100_000
        or iterations > 2_000_000
        or not salt
        or not expected_digest
    ):
        return False

    supplied_digest = hashlib.pbkdf2_hmac(
        "sha256",
        value.encode("utf-8"),
        salt,
        iterations,
    )
    return hmac.compare_digest(supplied_digest, expected_digest)


def _sign(secret_key: str, payload: str) -> str:
    return hmac.new(
        secret_key.encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _create_token(request: Request, account_id: int) -> tuple[str, str]:
    expires_at = (
        datetime.now() + timedelta(hours=TEACHER_TOKEN_TTL_HOURS)
    ).isoformat(timespec="seconds")
    payload = f"{TEACHER_TOKEN_VERSION}|{account_id}|{expires_at}"
    signature = _sign(request.app.state.settings.secret_key, payload)
    return f"{payload}|{signature}", expires_at


def _token_account_id(request: Request) -> int:
    authorization = request.headers.get("Authorization", "")
    scheme, separator, token = authorization.partition(" ")
    if separator != " " or scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="请重新登录")

    parts = token.split("|")
    if len(parts) != 4:
        raise HTTPException(status_code=401, detail="请重新登录")
    version, account_id_text, expires_at, supplied_signature = parts
    if version != TEACHER_TOKEN_VERSION:
        raise HTTPException(status_code=401, detail="请重新登录")

    try:
        account_id = int(account_id_text)
        expiry = datetime.fromisoformat(expires_at)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="请重新登录") from exc
    if account_id <= 0 or expiry <= datetime.now():
        raise HTTPException(status_code=401, detail="请重新登录")

    payload = f"{version}|{account_id}|{expires_at}"
    expected_signature = _sign(request.app.state.settings.secret_key, payload)
    if not hmac.compare_digest(supplied_signature, expected_signature):
        raise HTTPException(status_code=401, detail="请重新登录")
    return account_id


def require_teacher_account(request: Request) -> AuthenticatedTeacher:
    account_id = _token_account_id(request)
    database = request.app.state.database
    with database.connection() as connection:
        row = database.fetchone(
            connection,
            """
            SELECT id, nickname, enabled, created_at
            FROM teacher_accounts
            WHERE id = ?
            """,
            (account_id,),
        )
    if row is None:
        raise HTTPException(status_code=401, detail="教师身份无效")
    if not bool(database.row_value(row, "enabled")):
        raise HTTPException(status_code=403, detail="账号已停用")
    return AuthenticatedTeacher(
        id=int(database.row_value(row, "id")),
        nickname=str(database.row_value(row, "nickname")),
        created_at=str(database.row_value(row, "created_at")),
    )


def _public_account(row: Any, database: Any) -> dict[str, Any]:
    return {
        "id": int(database.row_value(row, "id")),
        "nickname": str(database.row_value(row, "nickname")),
        "enabled": bool(database.row_value(row, "enabled")),
        "created_at": str(database.row_value(row, "created_at")),
    }


@router.post("/api/teacher-accounts/login")
async def login_teacher_account(request: Request) -> dict:
    payload = await _json_object(request)
    nickname = _normalized_nickname(payload.get("nickname"))
    password = payload.get("password")
    if not isinstance(password, str) or not password:
        raise HTTPException(status_code=400, detail="密码不能为空")

    database = request.app.state.database
    with database.connection() as connection:
        row = database.fetchone(
            connection,
            """
            SELECT id, nickname, password_hash, enabled, created_at
            FROM teacher_accounts
            WHERE nickname = ?
            """,
            (nickname,),
        )
    if row is None:
        raise HTTPException(status_code=401, detail="昵称不存在")
    if not _password_matches(password, database.row_value(row, "password_hash")):
        raise HTTPException(status_code=401, detail="密码错误")
    if not bool(database.row_value(row, "enabled")):
        raise HTTPException(status_code=403, detail="账号已停用")

    account_id = int(database.row_value(row, "id"))
    token, expires_at = _create_token(request, account_id)
    return {
        "ok": True,
        "token": token,
        "token_type": "Bearer",
        "expires_at": expires_at,
        "teacher": _public_account(row, database),
    }


@router.get("/api/teacher-accounts/me")
def get_current_teacher_account(request: Request) -> dict:
    account = require_teacher_account(request)
    return {
        "ok": True,
        "teacher": {
            "id": account.id,
            "nickname": account.nickname,
            "created_at": account.created_at,
        },
    }


@router.get("/api/admin/teacher-accounts")
def list_teacher_accounts(request: Request) -> dict:
    _require_admin_secret(request)
    database = request.app.state.database
    with database.connection() as connection:
        rows = database.fetchall(
            connection,
            """
            SELECT id, nickname, enabled, created_at
            FROM teacher_accounts
            ORDER BY id
            """,
        )
    return {
        "ok": True,
        "teachers": [_public_account(row, database) for row in rows],
    }


@router.post("/api/admin/teacher-accounts", status_code=201)
async def create_teacher_account(request: Request) -> dict:
    _require_admin_secret(request)
    payload = await _json_object(request)
    nickname = _normalized_nickname(payload.get("nickname"))
    password_hash = _new_password_hash(payload.get("password"))
    enabled = payload.get("enabled", True)
    if not isinstance(enabled, bool):
        raise HTTPException(status_code=400, detail="enabled 必须是布尔值")

    database = request.app.state.database
    created_at = datetime.now().isoformat(timespec="seconds")
    with database.transaction() as connection:
        cursor = database.execute(
            connection,
            """
            INSERT INTO teacher_accounts
              (nickname, password_hash, enabled, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(nickname) DO NOTHING
            """,
            (nickname, password_hash, 1 if enabled else 0, created_at),
        )
        if int(getattr(cursor, "rowcount", 0) or 0) == 0:
            raise HTTPException(status_code=409, detail="昵称已存在")
        row = database.fetchone(
            connection,
            """
            SELECT id, nickname, enabled, created_at
            FROM teacher_accounts
            WHERE nickname = ?
            """,
            (nickname,),
        )
        if row is None:
            raise HTTPException(status_code=500, detail="教师账号创建失败")

    return {"ok": True, "teacher": _public_account(row, database)}


@router.post("/api/admin/teacher-accounts/{account_id}/disable")
def disable_teacher_account(account_id: int, request: Request) -> dict:
    _require_admin_secret(request)
    if account_id <= 0:
        raise HTTPException(status_code=404, detail="教师账号不存在")

    database = request.app.state.database
    with database.transaction() as connection:
        existing = database.fetchone(
            connection,
            "SELECT enabled FROM teacher_accounts WHERE id = ?",
            (account_id,),
        )
        if existing is None:
            raise HTTPException(status_code=404, detail="教师账号不存在")
        was_enabled = bool(database.row_value(existing, "enabled"))
        database.execute(
            connection,
            "UPDATE teacher_accounts SET enabled = 0 WHERE id = ?",
            (account_id,),
        )
        row = database.fetchone(
            connection,
            """
            SELECT id, nickname, enabled, created_at
            FROM teacher_accounts
            WHERE id = ?
            """,
            (account_id,),
        )

    return {
        "ok": True,
        "changed": was_enabled,
        "teacher": _public_account(row, database),
    }
