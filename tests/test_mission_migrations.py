# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Numbered SQL migrations: up/down/status and unknown-version refusal."""
from __future__ import annotations

import sqlite3

import pytest

from nereid_agent.missions.errors import MigrationError, UnknownDatabaseVersion
from nereid_agent.missions.migrate import (
    connect,
    migrate_down,
    migrate_up,
    status,
)
from nereid_agent.missions.store import MissionStore

EXPECTED_TABLES = {
    "missions",
    "mission_steps",
    "mission_step_attempts",
    "mission_events",
    "delivery_messages",
    "event_outbox",
    "audit_outbox",
    "artifacts",
    "schema_migrations",
}


def test_migration_up_creates_schema_and_status(tmp_path):
    db = tmp_path / "m.db"
    applied = migrate_up(db)
    assert applied == [1, 2]

    report = status(db)
    assert report["exists"] is True
    assert report["current"] == 2
    assert report["latest"] == 2
    assert report["pending"] == []
    assert report["needs_migration"] is False

    conn = sqlite3.connect(db)
    try:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert EXPECTED_TABLES <= tables
        versions = conn.execute("SELECT version, name FROM schema_migrations ORDER BY version").fetchall()
        assert versions == [(1, "mission_delivery"), (2, "outbox_artifacts")]
    finally:
        conn.close()

    # Re-running up is a no-op (idempotent).
    assert migrate_up(db) == []


def test_migration_down_one_step_drops_only_002(tmp_path):
    db = tmp_path / "m.db"
    migrate_up(db)
    rolled = migrate_down(db, target=1)
    assert rolled == [2]

    report = status(db)
    assert report["current"] == 1
    assert report["pending"] == [2]

    conn = sqlite3.connect(db)
    try:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert "event_outbox" not in tables
        assert "audit_outbox" not in tables
        assert "artifacts" not in tables
        # 001 tables remain.
        assert "missions" in tables
        assert "delivery_messages" in tables
        # The runner-owned version table remains.
        assert "schema_migrations" in tables
        assert conn.execute("SELECT version FROM schema_migrations").fetchall() == [(1,)]
    finally:
        conn.close()

    # Up again restores 002 cleanly.
    assert migrate_up(db) == [2]


def test_migration_down_all_drops_001_and_002_tables(tmp_path):
    db = tmp_path / "m.db"
    migrate_up(db)
    rolled = migrate_down(db)
    assert rolled == [2, 1]

    report = status(db)
    assert report["current"] == 0
    assert report["pending"] == [1, 2]

    conn = sqlite3.connect(db)
    try:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert "missions" not in tables
        assert "delivery_messages" not in tables
        assert "event_outbox" not in tables
        assert "artifacts" not in tables
        assert "schema_migrations" in tables
    finally:
        conn.close()

    # Up again restores the complete schema cleanly.
    assert migrate_up(db) == [1, 2]


def test_connect_enables_wal_and_foreign_keys(tmp_path):
    db = tmp_path / "m.db"
    migrate_up(db)
    conn = connect(db)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        conn.close()


def test_unknown_future_version_refused_by_status_and_store(tmp_path):
    db = tmp_path / "m.db"
    migrate_up(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO schema_migrations(version, name, applied_at) VALUES (999, 'future', 't')"
    )
    conn.commit()
    conn.close()

    with pytest.raises(UnknownDatabaseVersion, match="999"):
        status(db)
    with pytest.raises(UnknownDatabaseVersion):
        MissionStore.open(str(db))


def test_store_open_on_missing_or_unmigrated_db_gives_clear_error(tmp_path):
    missing = tmp_path / "nope.db"
    with pytest.raises(MigrationError, match="migrate up"):
        MissionStore.open(str(missing))

    raw = tmp_path / "raw.db"
    sqlite3.connect(raw).close()
    with pytest.raises(MigrationError, match="002"):
        MissionStore.open(str(raw))
