from __future__ import annotations

from cloud.db import Database


DDL_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS class_state (
      class_code TEXT PRIMARY KEY,
      reset_at   TEXT
    )
    """,
    """
CREATE TABLE IF NOT EXISTS classes_cloud (
      class_code   TEXT PRIMARY KEY,
      class_name   TEXT,
      teacher_name TEXT,
      class_admin_secret TEXT,
      class_secret TEXT NOT NULL,
      created_at   TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS devices (
      device_uuid TEXT PRIMARY KEY,
      class_code  TEXT NOT NULL,
      nickname    TEXT,
      student_no  TEXT,
      real_name   TEXT,
      verified_at TEXT,
      attempts    INTEGER DEFAULT 0,
      first_at    TEXT,
      last_at     TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS roster_cloud (
      class_code TEXT NOT NULL,
      student_no TEXT NOT NULL,
      real_name  TEXT NOT NULL,
      created_at TEXT,
      manual_submitted TEXT,
      PRIMARY KEY (class_code, student_no)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_devices_cloud_binding
    ON devices(class_code, student_no)
    """,
    """
    CREATE TABLE IF NOT EXISTS attempts_cloud (
      device_uuid TEXT NOT NULL,
      attempt_id  TEXT NOT NULL,
      class_code  TEXT NOT NULL,
      student_no  TEXT,
      qid         TEXT NOT NULL,
      correct     SMALLINT,
      use_sec     INTEGER,
      level       INTEGER,
      error_type  TEXT,
      ts          TEXT,
      received_at TEXT,
      PRIMARY KEY (device_uuid, attempt_id)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_attempts_cloud_class
    ON attempts_cloud(class_code)
    """,
)

LEADERBOARD_DAILY_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS leaderboard_daily (
  snapshot_date TEXT NOT NULL,
  scope         TEXT NOT NULL DEFAULT 'class',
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

LEADERBOARD_DAILY_POSTGRES_DDL = """
CREATE TABLE IF NOT EXISTS leaderboard_daily (
  snapshot_date TEXT NOT NULL,
  scope         TEXT NOT NULL DEFAULT 'class',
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

LEADERBOARD_SNAPSHOT_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS leaderboard_snapshot (
  snapshot_date TEXT NOT NULL,
  window_label  TEXT NOT NULL DEFAULT 'all',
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

LEADERBOARD_SNAPSHOT_POSTGRES_DDL = """
CREATE TABLE IF NOT EXISTS leaderboard_snapshot (
  snapshot_date TEXT NOT NULL,
  window_label  TEXT NOT NULL DEFAULT 'all',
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

LEADERBOARD_V2_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS leaderboard_v2 (
  snapshot_date TEXT NOT NULL,
  window_label  TEXT NOT NULL DEFAULT 'all',
  scope         TEXT NOT NULL,
  class_code    TEXT NOT NULL,
  device_key    TEXT NOT NULL,
  display_name  TEXT NOT NULL,
  done_count    INTEGER NOT NULL,
  correct_count INTEGER NOT NULL,
  accuracy      REAL NOT NULL,
  avg_seconds   REAL NOT NULL,
  score         REAL NOT NULL,
  rank          INTEGER NOT NULL,
  computed_at   TEXT NOT NULL,
  PRIMARY KEY (
    snapshot_date, window_label, scope, class_code, device_key
  )
)
"""

LEADERBOARD_V2_POSTGRES_DDL = """
CREATE TABLE IF NOT EXISTS leaderboard_v2 (
  snapshot_date TEXT NOT NULL,
  window_label  TEXT NOT NULL DEFAULT 'all',
  scope         TEXT NOT NULL,
  class_code    TEXT NOT NULL,
  device_key    TEXT NOT NULL,
  display_name  TEXT NOT NULL,
  done_count    INTEGER NOT NULL,
  correct_count INTEGER NOT NULL,
  accuracy      REAL NOT NULL,
  avg_seconds   REAL NOT NULL,
  score         REAL NOT NULL,
  rank          INTEGER NOT NULL,
  computed_at   TEXT NOT NULL,
  PRIMARY KEY (
    snapshot_date, window_label, scope, class_code, device_key
  )
)
"""

LEADERBOARD_TABLE_DDL_STATEMENTS = (
    (LEADERBOARD_DAILY_SQLITE_DDL, LEADERBOARD_DAILY_POSTGRES_DDL),
    (LEADERBOARD_SNAPSHOT_SQLITE_DDL, LEADERBOARD_SNAPSHOT_POSTGRES_DDL),
    (LEADERBOARD_V2_SQLITE_DDL, LEADERBOARD_V2_POSTGRES_DDL),
)

LEADERBOARD_INDEX_DDL_STATEMENTS = (
    """
    CREATE INDEX IF NOT EXISTS ix_lb_daily_scope_rank
    ON leaderboard_daily(snapshot_date, scope, rank)
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_lb_daily_class_rank
    ON leaderboard_daily(snapshot_date, class_code, rank)
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_lb_snapshot_window_rank
    ON leaderboard_snapshot(
      snapshot_date, window_label, scope, class_code, rank
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_lb_v2_window_rank
    ON leaderboard_v2(
      snapshot_date, window_label, scope, class_code, rank
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS ix_ac_class_student
    ON attempts_cloud(class_code, student_no)
    """,
)

DEVICE_REBIND_LOG_SQLITE_DDL = (
    """
CREATE TABLE IF NOT EXISTS device_rebind_log (
  id              INTEGER PRIMARY KEY AUTO"""
    """INCREMENT,
  class_code      TEXT NOT NULL,
  student_no      TEXT NOT NULL,
  old_device_uuid TEXT,
  new_device_uuid TEXT,
  reason          TEXT,
  ts              TEXT NOT NULL
)
"""
)

DEVICE_REBIND_LOG_POSTGRES_DDL = """
CREATE TABLE IF NOT EXISTS device_rebind_log (
  id              BIGSERIAL PRIMARY KEY,
  class_code      TEXT NOT NULL,
  student_no      TEXT NOT NULL,
  old_device_uuid TEXT,
  new_device_uuid TEXT,
  reason          TEXT,
  ts              TEXT NOT NULL
)
"""

DEVICE_REBIND_LOG_INDEX_DDL = """
CREATE INDEX IF NOT EXISTS idx_rebind_student
ON device_rebind_log(class_code, student_no, ts)
"""

CLASS_QBANK_CHANGE_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS class_qbank_change (
  seq        INTEGER PRIMARY KEY AUTO""" """INCREMENT,
  class_code TEXT NOT NULL,
  qid        TEXT NOT NULL,
  action     TEXT NOT NULL,
  payload    TEXT,
  updated_at TEXT NOT NULL,
  pushed_by  TEXT
)
"""

CLASS_QBANK_CHANGE_POSTGRES_DDL = """
CREATE TABLE IF NOT EXISTS class_qbank_change (
  seq        BIGSERIAL PRIMARY KEY,
  class_code TEXT NOT NULL,
  qid        TEXT NOT NULL,
  action     TEXT NOT NULL,
  payload    TEXT,
  updated_at TEXT NOT NULL,
  pushed_by  TEXT
)
"""

GLOBAL_QBANK_CHANGE_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS global_qbank_change (
  seq        INTEGER PRIMARY KEY AUTO""" """INCREMENT,
  qid        TEXT NOT NULL,
  action     TEXT NOT NULL,
  payload    TEXT,
  updated_at TEXT NOT NULL,
  pushed_by  TEXT,
  UNIQUE(qid)
)
"""

GLOBAL_QBANK_CHANGE_POSTGRES_DDL = """
CREATE TABLE IF NOT EXISTS global_qbank_change (
  seq        BIGSERIAL PRIMARY KEY,
  qid        TEXT NOT NULL,
  action     TEXT NOT NULL,
  payload    TEXT,
  updated_at TEXT NOT NULL,
  pushed_by  TEXT,
  UNIQUE(qid)
)
"""

REPORTS_CLOUD_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS reports_cloud (
  id          INTEGER PRIMARY KEY AUTO""" """INCREMENT,
  class_code  TEXT NOT NULL,
  device_uuid TEXT NOT NULL,
  student_no  TEXT,
  real_name   TEXT,
  qid         TEXT NOT NULL,
  kind        TEXT NOT NULL DEFAULT 'other',
  note        TEXT,
  created_at  TEXT NOT NULL,
  received_at TEXT NOT NULL,
  handled     INTEGER NOT NULL DEFAULT 0,
  handled_by  TEXT,
  UNIQUE(class_code, device_uuid, qid, kind)
)
"""

REPORTS_CLOUD_POSTGRES_DDL = """
CREATE TABLE IF NOT EXISTS reports_cloud (
  id          BIGSERIAL PRIMARY KEY,
  class_code  TEXT NOT NULL,
  device_uuid TEXT NOT NULL,
  student_no  TEXT,
  real_name   TEXT,
  qid         TEXT NOT NULL,
  kind        TEXT NOT NULL DEFAULT 'other',
  note        TEXT,
  created_at  TEXT NOT NULL,
  received_at TEXT NOT NULL,
  handled     INTEGER NOT NULL DEFAULT 0,
  handled_by  TEXT,
  UNIQUE(class_code, device_uuid, qid, kind)
)
"""

QBANK_TABLE_DDL_STATEMENTS = (
    (CLASS_QBANK_CHANGE_SQLITE_DDL, CLASS_QBANK_CHANGE_POSTGRES_DDL),
    (GLOBAL_QBANK_CHANGE_SQLITE_DDL, GLOBAL_QBANK_CHANGE_POSTGRES_DDL),
    (REPORTS_CLOUD_SQLITE_DDL, REPORTS_CLOUD_POSTGRES_DDL),
)

TEACHER_ACCOUNTS_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS teacher_accounts (
  id            INTEGER PRIMARY KEY AUTO""" """INCREMENT,
  nickname      TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  enabled       SMALLINT NOT NULL DEFAULT 1,
  created_at    TEXT NOT NULL
)
"""

TEACHER_ACCOUNTS_POSTGRES_DDL = """
CREATE TABLE IF NOT EXISTS teacher_accounts (
  id            BIGSERIAL PRIMARY KEY,
  nickname      TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  enabled       SMALLINT NOT NULL DEFAULT 1,
  created_at    TEXT NOT NULL
)
"""

TEACHER_ACCOUNT_TABLE_DDL_STATEMENTS = (
    (TEACHER_ACCOUNTS_SQLITE_DDL, TEACHER_ACCOUNTS_POSTGRES_DDL),
)

USAGE_EVENTS_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS usage_events (
  id           INTEGER PRIMARY KEY,
  device_uuid  TEXT NOT NULL,
  class_code   TEXT,
  nickname     TEXT,
  app_version  TEXT,
  platform     TEXT,
  event_type   TEXT NOT NULL,
  duration_sec INTEGER,
  event_date   TEXT NOT NULL,
  created_at   TEXT NOT NULL
)
"""

USAGE_EVENTS_POSTGRES_DDL = """
CREATE TABLE IF NOT EXISTS usage_events (
  id           SERIAL PRIMARY KEY,
  device_uuid  TEXT NOT NULL,
  class_code   TEXT,
  nickname     TEXT,
  app_version  TEXT,
  platform     TEXT,
  event_type   TEXT NOT NULL,
  duration_sec INTEGER,
  event_date   TEXT NOT NULL,
  created_at   TEXT NOT NULL
)
"""

USAGE_EVENT_TABLE_DDL_STATEMENTS = (
    (USAGE_EVENTS_SQLITE_DDL, USAGE_EVENTS_POSTGRES_DDL),
)

USAGE_EVENT_INDEX_DDL_STATEMENTS = (
    """
    CREATE INDEX IF NOT EXISTS idx_usage_events_date
    ON usage_events(event_date)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_usage_events_device
    ON usage_events(device_uuid, event_date)
    """,
)

QBANK_INDEX_DDL_STATEMENTS = (
    """
    CREATE INDEX IF NOT EXISTS idx_qbank_change_class_seq
    ON class_qbank_change(class_code, seq)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_reports_cloud_class
    ON reports_cloud(class_code, handled)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_global_qbank_change_seq
    ON global_qbank_change(seq)
    """,
)

BACKFILL_ATTEMPTS_STUDENT_NO_SQL = """
UPDATE attempts_cloud
SET student_no = (
  SELECT d.student_no
  FROM devices AS d
  WHERE d.device_uuid = attempts_cloud.device_uuid
    AND d.class_code = attempts_cloud.class_code
    AND d.student_no IS NOT NULL
)
WHERE (student_no IS NULL OR student_no = '')
  AND EXISTS (
    SELECT 1
    FROM devices AS d
    WHERE d.device_uuid = attempts_cloud.device_uuid
      AND d.class_code = attempts_cloud.class_code
      AND d.student_no IS NOT NULL
  )
"""

UNIFY_CLASS_SECRET_SQL = """
UPDATE classes_cloud
SET class_secret = class_admin_secret
WHERE class_admin_secret IS NOT NULL
  AND TRIM(class_admin_secret) <> ''
  AND (class_secret IS NULL OR class_secret <> class_admin_secret)
"""


def ensure_schema(database: Database) -> None:
    with database.transaction() as connection:
        for statement in DDL_STATEMENTS:
            connection.execute(statement)
        connection.execute(
            DEVICE_REBIND_LOG_SQLITE_DDL
            if database.backend == "sqlite"
            else DEVICE_REBIND_LOG_POSTGRES_DDL
        )
        connection.execute(DEVICE_REBIND_LOG_INDEX_DDL)

        for sqlite_ddl, postgres_ddl in QBANK_TABLE_DDL_STATEMENTS:
            connection.execute(
                sqlite_ddl if database.backend == "sqlite" else postgres_ddl
            )
        for sqlite_ddl, postgres_ddl in TEACHER_ACCOUNT_TABLE_DDL_STATEMENTS:
            connection.execute(
                sqlite_ddl if database.backend == "sqlite" else postgres_ddl
            )
        for sqlite_ddl, postgres_ddl in USAGE_EVENT_TABLE_DDL_STATEMENTS:
            connection.execute(
                sqlite_ddl if database.backend == "sqlite" else postgres_ddl
            )
        for statement in USAGE_EVENT_INDEX_DDL_STATEMENTS:
            connection.execute(statement)
        for statement in QBANK_INDEX_DDL_STATEMENTS:
            connection.execute(statement)
        for sqlite_ddl, postgres_ddl in LEADERBOARD_TABLE_DDL_STATEMENTS:
            connection.execute(
                sqlite_ddl if database.backend == "sqlite" else postgres_ddl
            )

        if database.backend == "sqlite":
            leaderboard_columns = [
                database.row_value(row, "name")
                for row in connection.execute(
                    "PRAGMA table_info(leaderboard_daily)"
                ).fetchall()
            ]
            if "scope" not in leaderboard_columns:
                connection.execute(
                    "ALTER TABLE leaderboard_daily "
                    "ADD COLUMN scope TEXT NOT NULL DEFAULT 'class'"
                )
        else:
            connection.execute(
                "ALTER TABLE leaderboard_daily "
                "ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'class'"
            )
        connection.execute(
            "UPDATE leaderboard_daily SET scope = 'class' "
            "WHERE scope IS NULL OR scope = ''"
        )

        if database.backend == "sqlite":
            columns = [
                database.row_value(row, "name")
                for row in connection.execute(
                    "PRAGMA table_info(classes_cloud)"
                ).fetchall()
            ]
        else:
            columns = [
                database.row_value(row, "column_name")
                for row in database.fetchall(
                    connection,
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'classes_cloud'
                    """,
                )
            ]
        if "class_admin_secret" not in columns:
            connection.execute(
                "ALTER TABLE classes_cloud ADD COLUMN class_admin_secret TEXT"
            )

        if database.backend == "sqlite":
            roster_columns = [
                database.row_value(row, "name")
                for row in connection.execute(
                    "PRAGMA table_info(roster_cloud)"
                ).fetchall()
            ]
            if "manual_submitted" not in roster_columns:
                connection.execute(
                    "ALTER TABLE roster_cloud ADD COLUMN manual_submitted TEXT"
                )
        else:
            connection.execute(
                "ALTER TABLE roster_cloud "
                "ADD COLUMN IF NOT EXISTS manual_submitted TEXT"
            )

        unify_cursor = database.execute(connection, UNIFY_CLASS_SECRET_SQL)
        raw_unified_rowcount = getattr(unify_cursor, "rowcount", None)
        unified = (
            raw_unified_rowcount
            if isinstance(raw_unified_rowcount, int) and raw_unified_rowcount >= 0
            else 0
        )
        suffix = (
            ""
            if isinstance(raw_unified_rowcount, int) and raw_unified_rowcount >= 0
            else " (rowcount unavailable)"
        )
        print(
            f"[cloud] unified class secrets migrated={unified}{suffix}",
            flush=True,
        )

        if database.backend == "sqlite":
            attempt_columns = [
                database.row_value(row, "name")
                for row in connection.execute(
                    "PRAGMA table_info(attempts_cloud)"
                ).fetchall()
            ]
            if "student_no" not in attempt_columns:
                connection.execute(
                    "ALTER TABLE attempts_cloud ADD COLUMN student_no TEXT"
                )
            if "level" not in attempt_columns:
                connection.execute(
                    "ALTER TABLE attempts_cloud ADD COLUMN level INTEGER"
                )
        else:
            connection.execute(
                "ALTER TABLE attempts_cloud "
                "ADD COLUMN IF NOT EXISTS student_no TEXT"
            )
            connection.execute(
                "ALTER TABLE attempts_cloud "
                "ADD COLUMN IF NOT EXISTS level INTEGER"
            )

        backfill_cursor = database.execute(
            connection, BACKFILL_ATTEMPTS_STUDENT_NO_SQL
        )
        raw_rowcount = getattr(backfill_cursor, "rowcount", None)
        if isinstance(raw_rowcount, int) and raw_rowcount >= 0:
            backfilled = raw_rowcount
            suffix = ""
        else:
            backfilled = 0
            suffix = " (rowcount unavailable)"
        print(
            f"[cloud] backfilled attempts.student_no rows={backfilled}{suffix}",
            flush=True,
        )

        # attempts_cloud.student_no may be added by the migration above.
        for statement in LEADERBOARD_INDEX_DDL_STATEMENTS:
            connection.execute(statement)
