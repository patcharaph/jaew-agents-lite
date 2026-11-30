import sqlite3

import pytest

from jaew_lite.db import connect, migrate, schema_version


def test_migrate_is_idempotent(tmp_path):
    conn = connect(tmp_path / "a.db")
    v1 = migrate(conn)
    v2 = migrate(conn)
    assert v1 == v2 == schema_version(conn) >= 1
    rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    assert len(rows) == v1


def test_migrations_apply_in_order_and_only_once(tmp_path):
    conn = connect(tmp_path / "b.db")
    migs = [
        (2, "INSERT INTO t (x) VALUES ('second');"),
        (1, "CREATE TABLE t (x TEXT);"),
    ]
    assert migrate(conn, migs) == 2
    assert migrate(conn, migs) == 2
    assert [r["x"] for r in conn.execute("SELECT x FROM t")] == ["second"]


def test_failed_migration_rolls_back(tmp_path):
    conn = connect(tmp_path / "c.db")
    migrate(conn, [(1, "CREATE TABLE t (x TEXT);")])
    with pytest.raises(sqlite3.Error):
        migrate(conn, [(1, ""), (2, "CREATE TABLE u (y TEXT); SELECT * FROM nope;")])
    conn.rollback()
    assert schema_version(conn) == 1
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "u" not in tables
