import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from types import SimpleNamespace

import pytest

from modules.storage.sqlite import SQLiteMigrationRunner


def _migration(version: int, filename: str, sql: str) -> tuple[int, str, str, str]:
    return version, filename, sql, hashlib.sha256(sql.encode("utf-8")).hexdigest()


def test_packaged_migrations_create_schema_once(tmp_path):
    db_path = str(tmp_path / "cyber_autoagent.db")
    runner = SQLiteMigrationRunner(db_path)

    runner.migrate()
    runner.migrate()

    with closing(sqlite3.connect(db_path)) as conn, conn:
        applied = conn.execute(
            "SELECT version, filename FROM schema_migrations ORDER BY version"
        ).fetchall()
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        metric_columns = {row[1] for row in conn.execute("PRAGMA table_info(operation_model_metrics)")}
        task_columns = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
        mfa_challenge_columns = {row[1] for row in conn.execute("PRAGMA table_info(mfa_challenges)")}
        rotation_columns = {row[1] for row in conn.execute("PRAGMA table_info(credential_rotation_requests)")}
        credential_task_authorization_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(credential_task_authorizations)")
        }
        plan_columns = {row[1] for row in conn.execute("PRAGMA table_info(plans)")}
        operation_columns = {row[1] for row in conn.execute("PRAGMA table_info(operations)")}
    assert {"ctf_mode", "flag_format", "flag_length"}.issubset(operation_columns)
    assert applied == [
        (1, "0001_initial_schema.sql"),
        (2, "0002_operation_model_metrics.sql"),
        (3, "0003_finding_evidence_receipts.sql"),
        (4, "0004_model_metric_correction_categories.sql"),
        (5, "0005_task_replacement_lineage.sql"),
        (6, "0006_task_recovery_context.sql"),
        (7, "0007_credential_store.sql"),
        (8, "0008_mfa_challenge_task_scope.sql"),
        (9, "0009_credential_rotation_requests.sql"),
        (10, "0010_credential_rotation_lifecycle.sql"),
        (11, "0011_authentication_flow_records.sql"),
        (12, "0012_task_credential_authorizations.sql"),
        (13, "0013_authentication_worker_authorizations.sql"),
        (14, "0014_techniques.sql"),
        (15, "0015_technique_use_context.sql"),
        (16, "0016_technique_generation_version.sql"),
        (17, "0017_drop_plans_current_phase.sql"),
        (18, "0018_task_priority.sql"),
        (19, "0019_phase_creation_ledger.sql"),
        (20, "0020_operation_ctf_config.sql"),
    ]
    assert "current_phase" not in plan_columns
    assert {"logical_target", "operation_id", "objective", "total_phases"}.issubset(plan_columns)
    assert {
        "operations", "plans", "tasks", "operation_model_metrics", "finding_evidence_receipts",
        "credential_records", "credential_status_events", "credential_usage_records", "mfa_challenges",
        "credential_rotation_requests",
        "authentication_flow_records",
        "credential_task_authorizations",
        "phase_creation_ledger",
    }.issubset(tables)
    assert "correction_categories" in metric_columns
    assert "auth_context" in task_columns
    assert "priority" in task_columns
    assert "task_uid" in mfa_challenge_columns
    assert {"staged_credential_id", "completed_at"}.issubset(rotation_columns)
    assert {"logical_target", "operation_id", "task_uid", "credential_id", "authorization_kind"}.issubset(
        credential_task_authorization_columns
    )


def test_task_replacement_lineage_migrates_existing_database(tmp_path, monkeypatch):
    db_path = str(tmp_path / "legacy.db")
    packaged_migrations = SQLiteMigrationRunner._load_migrations()
    legacy_migrations = [migration for migration in packaged_migrations if migration[0] < 5]
    monkeypatch.setattr(SQLiteMigrationRunner, "_load_migrations", staticmethod(lambda: legacy_migrations))
    SQLiteMigrationRunner(db_path).migrate()

    monkeypatch.setattr(SQLiteMigrationRunner, "_load_migrations", staticmethod(lambda: packaged_migrations))
    SQLiteMigrationRunner(db_path).migrate()

    with closing(sqlite3.connect(db_path)) as conn, conn:
        task_columns = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
    assert {"replacement_of", "supersedes_criteria", "recovery_context"}.issubset(task_columns)


def test_concurrent_startup_applies_each_migration_once(tmp_path):
    db_path = str(tmp_path / "concurrent.db")

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: SQLiteMigrationRunner(db_path).migrate(), range(2)))

    assert results == [None, None]
    with closing(sqlite3.connect(db_path)) as conn, conn:
        assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 20


def test_technique_use_context_migration_preserves_existing_feedback(tmp_path, monkeypatch):
    path = str(tmp_path / "technique-legacy.db")
    migrations = SQLiteMigrationRunner._load_migrations()
    monkeypatch.setattr(SQLiteMigrationRunner, "_load_migrations", staticmethod(
        lambda: [migration for migration in migrations if migration[0] < 15],
    ))
    SQLiteMigrationRunner(path).migrate()
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "INSERT INTO technique_revisions "
            "(revision_id,lineage,source_sha256,origin,active,document_collection,created_at,score_count,score_total) "
            "VALUES ('revision','lineage','digest','generated',1,'documents',0,1,1)"
        )
        connection.execute(
            "INSERT INTO technique_uses(operation_id,task_uid,revision_id,score,reason,created_at) "
            "VALUES ('op','task','revision',1,'Useful',0)"
        )
    monkeypatch.setattr(SQLiteMigrationRunner, "_load_migrations", staticmethod(lambda: migrations))
    SQLiteMigrationRunner(path).migrate()
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT score,reason,use_context FROM technique_uses").fetchone() == (1, "Useful", "{}")
        assert connection.execute("SELECT score_count,score_total FROM technique_revisions").fetchone() == (1, 1)


def test_migrations_are_applied_in_version_order(tmp_path, monkeypatch):
    db_path = str(tmp_path / "ordered.db")
    migrations = [
        _migration(2, "0002_second.sql", "ALTER TABLE example ADD COLUMN value TEXT;"),
        _migration(1, "0001_first.sql", "CREATE TABLE example (id INTEGER PRIMARY KEY);"),
    ]
    monkeypatch.setattr(SQLiteMigrationRunner, "_load_migrations", staticmethod(lambda: migrations))

    SQLiteMigrationRunner(db_path).migrate()

    with closing(sqlite3.connect(db_path)) as conn, conn:
        versions = [row[0] for row in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]
        columns = [row[1] for row in conn.execute("PRAGMA table_info(example)")]
    assert versions == [1, 2]
    assert columns == ["id", "value"]


def test_failed_migration_rolls_back_schema_and_ledger(tmp_path, monkeypatch):
    db_path = str(tmp_path / "failed.db")
    sql = "CREATE TABLE should_rollback (id INTEGER); INVALID SQL;"
    monkeypatch.setattr(
        SQLiteMigrationRunner,
        "_load_migrations",
        staticmethod(lambda: [_migration(1, "0001_failed.sql", sql)]),
    )

    with pytest.raises(sqlite3.DatabaseError):
        SQLiteMigrationRunner(db_path).migrate()

    with closing(sqlite3.connect(db_path)) as conn, conn:
        assert conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'should_rollback'"
        ).fetchone() is None
        assert conn.execute("SELECT version FROM schema_migrations").fetchall() == []


def test_changed_applied_migration_is_rejected(tmp_path, monkeypatch):
    db_path = str(tmp_path / "changed.db")
    initial = _migration(1, "0001_initial.sql", "CREATE TABLE example (id INTEGER);")
    monkeypatch.setattr(SQLiteMigrationRunner, "_load_migrations", staticmethod(lambda: [initial]))
    SQLiteMigrationRunner(db_path).migrate()

    changed = _migration(1, "0001_initial.sql", "CREATE TABLE example (id TEXT);")
    monkeypatch.setattr(SQLiteMigrationRunner, "_load_migrations", staticmethod(lambda: [changed]))

    with pytest.raises(RuntimeError, match="Applied migration 0001 has changed"):
        SQLiteMigrationRunner(db_path).migrate()


def test_unknown_applied_migration_is_rejected(tmp_path):
    db_path = str(tmp_path / "unknown.db")
    SQLiteMigrationRunner(db_path).migrate()
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            "INSERT INTO schema_migrations(version, filename, checksum, applied_at) VALUES (?, ?, ?, ?)",
            (9999, "9999_unknown.sql", "checksum", "now"),
        )

    with pytest.raises(RuntimeError, match="unknown migration versions"):
        SQLiteMigrationRunner(db_path).migrate()


def test_transaction_control_in_migration_is_rejected(tmp_path, monkeypatch):
    migration = _migration(1, "0001_bad.sql", "BEGIN; CREATE TABLE example (id INTEGER); COMMIT;")
    monkeypatch.setattr(SQLiteMigrationRunner, "_load_migrations", staticmethod(lambda: [migration]))

    with pytest.raises(RuntimeError, match="must not contain transaction control"):
        SQLiteMigrationRunner(str(tmp_path / "transaction.db")).migrate()


def test_invalid_migration_filename_is_rejected(monkeypatch):
    root = SimpleNamespace(iterdir=lambda: [SimpleNamespace(name="invalid.sql")])
    monkeypatch.setattr("modules.storage.sqlite.resources.files", lambda _package: root)

    with pytest.raises(RuntimeError, match="Invalid migration filename"):
        SQLiteMigrationRunner._load_migrations()


def test_migration_runner_tolerates_wal_lock_and_reconciles_concurrent_migrations(tmp_path, monkeypatch):
    migration = _migration(1, "0001_example.sql", "CREATE TABLE example (id INTEGER);")
    monkeypatch.setattr(SQLiteMigrationRunner, "_load_migrations", staticmethod(lambda: [migration]))
    original_connect = sqlite3.connect

    class ConnectionProxy:
        def __init__(self, connection, *, concurrent_row=None, lock_wal=False):
            self.connection = connection
            self.concurrent_row = concurrent_row
            self.lock_wal = lock_wal

        def __enter__(self):
            self.connection.__enter__()
            return self

        def __exit__(self, *args):
            return self.connection.__exit__(*args)

        def __getattr__(self, name):
            return getattr(self.connection, name)

        def execute(self, statement, parameters=()):
            if self.lock_wal and statement == "PRAGMA journal_mode = WAL":
                raise sqlite3.OperationalError("database is locked")
            if self.concurrent_row is not None and statement.startswith("SELECT filename, checksum"):
                return SimpleNamespace(fetchone=lambda: self.concurrent_row)
            return self.connection.execute(statement, parameters)

    wal_path = str(tmp_path / "wal-lock.db")
    monkeypatch.setattr(
        "modules.storage.sqlite.sqlite3.connect",
        lambda *args, **kwargs: ConnectionProxy(original_connect(*args, **kwargs), lock_wal=True),
    )
    SQLiteMigrationRunner(wal_path).migrate()

    concurrent_path = str(tmp_path / "concurrent-row.db")
    matching_row = (migration[1], migration[3])
    monkeypatch.setattr(
        "modules.storage.sqlite.sqlite3.connect",
        lambda *args, **kwargs: ConnectionProxy(original_connect(*args, **kwargs), concurrent_row=matching_row),
    )
    SQLiteMigrationRunner(concurrent_path).migrate()

    changed_row = (migration[1], "changed")
    monkeypatch.setattr(
        "modules.storage.sqlite.sqlite3.connect",
        lambda *args, **kwargs: ConnectionProxy(original_connect(*args, **kwargs), concurrent_row=changed_row),
    )
    with pytest.raises(RuntimeError, match="Applied migration 0001 has changed"):
        SQLiteMigrationRunner(str(tmp_path / "concurrent-changed.db")).migrate()


def test_migration_loader_rejects_duplicate_versions_and_ignores_non_sql_files(monkeypatch):
    root = SimpleNamespace(
        iterdir=lambda: [
            SimpleNamespace(name="README.txt"),
            SimpleNamespace(name="0001_first.sql", read_text=lambda **_kwargs: "SELECT 1;"),
            SimpleNamespace(name="0001_second.sql", read_text=lambda **_kwargs: "SELECT 2;"),
        ]
    )
    monkeypatch.setattr("modules.storage.sqlite.resources.files", lambda _package: root)

    with pytest.raises(RuntimeError, match="Duplicate migration version: 0001"):
        SQLiteMigrationRunner._load_migrations()


def test_statement_splitter_handles_quoted_semicolons_and_rejects_incomplete_sql(monkeypatch):
    statements = SQLiteMigrationRunner._split_statements(
        "CREATE TABLE example (value TEXT); INSERT INTO example VALUES ('a;b');"
    )

    assert len(statements) == 2
    with pytest.raises(RuntimeError, match="incomplete SQL statement"):
        SQLiteMigrationRunner._split_statements("CREATE TABLE incomplete (id INTEGER)")

    monkeypatch.setattr("modules.storage.sqlite.sqlite3.complete_statement", lambda _sql: True)
    assert SQLiteMigrationRunner._split_statements("SELECT 1") == ["SELECT 1"]


def test_worker_authorization_migration_preserves_existing_permissions(tmp_path, monkeypatch):
    from modules.tools.memory import SQLiteApplicationStore

    db_path = str(tmp_path / "authorization-upgrade.db")
    migrations = SQLiteMigrationRunner._load_migrations()
    monkeypatch.setattr(SQLiteMigrationRunner, "_load_migrations", staticmethod(lambda: migrations[:-1]))
    store = SQLiteApplicationStore(db_path, "target")
    credential = store.store_credential("op", {
        "credential_type": "username_password", "target": "https://target.test", "role": "member",
        "payload": {"username": "member", "password": "migration-secret"},
        "origin": "provided", "management_policy": "user", "status": "unknown",
    })
    store.authorize_credential_for_task("op", credential["credential_id"], "task", "reused_authenticated_context")
    with closing(sqlite3.connect(db_path)) as conn:
        before = conn.execute("SELECT * FROM credential_task_authorizations").fetchall()
    monkeypatch.setattr(SQLiteMigrationRunner, "_load_migrations", staticmethod(lambda: migrations))
    SQLiteMigrationRunner(db_path).migrate()
    with closing(sqlite3.connect(db_path)) as conn, conn:
        assert conn.execute("SELECT * FROM credential_task_authorizations").fetchall() == before
        conn.execute(
            "INSERT INTO credential_task_authorizations VALUES (?, ?, ?, ?, ?, ?)",
            ("target", "op", "new-task", credential["credential_id"], "authentication_worker", "now"),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO credential_task_authorizations VALUES (?, ?, ?, ?, ?, ?)",
                ("target", "op", "bad-task", credential["credential_id"], "unknown", "now"),
            )
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_task_priority_migrates_existing_database_with_default(tmp_path, monkeypatch):
    db_path = str(tmp_path / "legacy-task-priority.db")
    packaged_migrations = SQLiteMigrationRunner._load_migrations()
    legacy_migrations = [migration for migration in packaged_migrations if migration[0] < 18]
    monkeypatch.setattr(SQLiteMigrationRunner, "_load_migrations", staticmethod(lambda: legacy_migrations))
    SQLiteMigrationRunner(db_path).migrate()
    with closing(sqlite3.connect(db_path)) as conn, conn:
        assert "priority" not in {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
        conn.execute(
            "INSERT INTO operations(logical_target, operation_id, created_at) VALUES ('target', 'op', 'now')"
        )
        conn.execute(
            "INSERT INTO tasks(logical_target, task_uid, operation_id, acceptance_contract) "
            "VALUES ('target', 'legacy-task', 'op', '{}')"
        )
    monkeypatch.setattr(SQLiteMigrationRunner, "_load_migrations", staticmethod(lambda: packaged_migrations))
    SQLiteMigrationRunner(db_path).migrate()
    with closing(sqlite3.connect(db_path)) as conn, conn:
        assert "priority" in {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
        assert conn.execute("SELECT priority FROM tasks WHERE task_uid = 'legacy-task'").fetchone() == (100,)


def test_plans_current_phase_drop_migrates_existing_database(tmp_path, monkeypatch):
    db_path = str(tmp_path / "legacy-current-phase.db")
    packaged_migrations = SQLiteMigrationRunner._load_migrations()
    legacy_migrations = [migration for migration in packaged_migrations if migration[0] < 17]
    monkeypatch.setattr(SQLiteMigrationRunner, "_load_migrations", staticmethod(lambda: legacy_migrations))
    SQLiteMigrationRunner(db_path).migrate()
    with closing(sqlite3.connect(db_path)) as conn, conn:
        assert "current_phase" in {row[1] for row in conn.execute("PRAGMA table_info(plans)")}
    monkeypatch.setattr(SQLiteMigrationRunner, "_load_migrations", staticmethod(lambda: packaged_migrations))
    SQLiteMigrationRunner(db_path).migrate()
    with closing(sqlite3.connect(db_path)) as conn, conn:
        assert "current_phase" not in {row[1] for row in conn.execute("PRAGMA table_info(plans)")}
