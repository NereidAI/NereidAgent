# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Numbered SQL migration runner for the Mission/delivery SQLite store.

Migrations are paired files at the repository ``migrations/`` directory::

    001_mission_delivery.up.sql
    001_mission_delivery.down.sql

Applied versions are recorded in ``schema_migrations`` (version, name,
applied_at). A database that records a version this build does not ship is
refused with :class:`UnknownDatabaseVersion` - a newer/unknown database must
never be silently migrated or operated on.

The route/service layer does NOT auto-migrate a production database on
startup; ``main.py`` only opens/checks the database and reports a clear 503
when migrations are missing. Tests and operators call this module explicitly::

    python -m nereid_agent.missions.migrate status --db /var/lib/nereid-agent/missions.db
    python -m nereid_agent.missions.migrate up     --db /var/lib/nereid-agent/missions.db
    python -m nereid_agent.missions.migrate down   --db /var/lib/nereid-agent/missions.db
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .errors import MigrationError, UnknownDatabaseVersion

#: Repository-root migrations directory (nereid_agent/missions/migrate.py
#: -> parents[2] is the repository root).
DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"

_VERSION_RE = re.compile(r"^(\d{3})_([A-Za-z0-9_]+)\.(up|down)\.sql$")


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    up_path: Path
    down_path: Path


def migrations_directory() -> Path:
    return Path(os.environ.get("NEREIDAGENT_MIGRATIONS_DIR", DEFAULT_MIGRATIONS_DIR))


def discover_migrations(directory: Path | str | None = None) -> list[Migration]:
    """Return all paired migrations ordered by version."""
    root = Path(directory) if directory else migrations_directory()
    found: dict[int, dict[str, Path]] = {}
    names: dict[int, str] = {}
    for path in sorted(root.glob("*.sql")):
        match = _VERSION_RE.match(path.name)
        if not match:
            continue
        version = int(match.group(1))
        names[version] = match.group(2)
        found.setdefault(version, {})[match.group(3)] = path
    result: list[Migration] = []
    for version in sorted(found):
        pair = found[version]
        if "up" not in pair or "down" not in pair:
            raise MigrationError(
                f"migration {version:03d} must have paired .up.sql and .down.sql files"
            )
        result.append(
            Migration(
                version=version,
                name=names[version],
                up_path=pair["up"],
                down_path=pair["down"],
            )
        )
    return result


def connect(db_path: Path | str) -> sqlite3.Connection:
    """Open a SQLite connection with the suite-required pragmas.

    WAL allows the route thread and runner thread to coexist; foreign keys
    enforce ON DELETE CASCADE; a busy timeout absorbs short write contention.
    """
    path = Path(db_path)
    if path.parent and str(path.parent) not in ("", "."):
        path.parent.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False: the EdgeX/FastAPI route invokes the handler in
    # a worker thread via asyncio.to_thread; MissionStore serializes use with
    # its reentrant lock and WAL/busy_timeout absorb cross-thread writes.
    conn = sqlite3.connect(str(path), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def ensure_version_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version    INTEGER PRIMARY KEY,
            name       TEXT NOT NULL,
            applied_at TEXT NOT NULL
        )
        """
    )
    conn.commit()


def applied_versions(conn: sqlite3.Connection) -> dict[int, str]:
    ensure_version_table(conn)
    rows = conn.execute(
        "SELECT version, applied_at FROM schema_migrations ORDER BY version"
    ).fetchall()
    return {int(row["version"]): row["applied_at"] for row in rows}


def _check_known_versions(applied: dict[int, str], available: list[Migration]) -> None:
    known = {m.version for m in available}
    unknown = sorted(set(applied) - known)
    if unknown:
        raise UnknownDatabaseVersion(
            "database records migration version(s) "
            f"{', '.join(f'{v:03d}' for v in unknown)} not shipped by this build; "
            "refusing to operate on a newer/unknown schema"
        )


def status(db_path: Path | str, directory: Path | str | None = None) -> dict:
    """Return current migration status; raise on a newer/unknown database."""
    available = discover_migrations(directory)
    path = Path(db_path)
    if not path.exists():
        return {
            "db": str(path),
            "current": 0,
            "latest": available[-1].version if available else 0,
            "applied": [],
            "pending": [m.version for m in available],
            "needs_migration": True,
            "exists": False,
        }
    conn = connect(path)
    try:
        applied = applied_versions(conn)
        _check_known_versions(applied, available)
    finally:
        conn.close()
    current = max(applied, default=0)
    pending = [m.version for m in available if m.version not in applied]
    return {
        "db": str(path),
        "exists": True,
        "current": current,
        "latest": available[-1].version if available else 0,
        "applied": sorted(applied),
        "pending": pending,
        "needs_migration": bool(pending),
    }


def migrate_up(
    db_path: Path | str,
    target: int | None = None,
    directory: Path | str | None = None,
) -> list[int]:
    """Apply pending migrations in order up to ``target`` (all if None)."""
    available = discover_migrations(directory)
    conn = connect(db_path)
    applied_now: list[int] = []
    try:
        ensure_version_table(conn)
        applied = applied_versions(conn)
        _check_known_versions(applied, available)
        for migration in available:
            if migration.version in applied:
                continue
            if target is not None and migration.version > target:
                break
            sql = migration.up_path.read_text(encoding="utf-8")
            # executescript commits any open transaction first; our DDL is
            # idempotent and each version row is recorded immediately after.
            conn.executescript(sql)
            conn.execute(
                "INSERT INTO schema_migrations(version, name, applied_at) "
                "VALUES (?, ?, ?)",
                (
                    migration.version,
                    migration.name,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.commit()
            applied_now.append(migration.version)
        return applied_now
    finally:
        conn.close()


def migrate_down(
    db_path: Path | str,
    target: int = 0,
    directory: Path | str | None = None,
) -> list[int]:
    """Roll migrations back in reverse until ``target`` remains applied."""
    available = {m.version: m for m in discover_migrations(directory)}
    conn = connect(db_path)
    rolled_back: list[int] = []
    try:
        ensure_version_table(conn)
        applied = applied_versions(conn)
        _check_known_versions(applied, list(available.values()))
        for version in sorted(applied, reverse=True):
            if version <= target:
                break
            migration = available.get(version)
            if migration is None:
                raise UnknownDatabaseVersion(
                    f"cannot roll back unknown migration {version:03d}"
                )
            conn.executescript(migration.down_path.read_text(encoding="utf-8"))
            conn.execute("DELETE FROM schema_migrations WHERE version = ?", (version,))
            conn.commit()
            rolled_back.append(version)
        return rolled_back
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m nereid_agent.missions.migrate",
        description="Manage the NereidAgent Mission/delivery SQLite schema.",
    )
    parser.add_argument("action", choices=("up", "down", "status"))
    parser.add_argument("--db", required=True, help="SQLite database path")
    parser.add_argument("--target", type=int, default=None, help="Target version")
    parser.add_argument("--migrations-dir", default=None)
    args = parser.parse_args(argv)

    directory = args.migrations_dir or None
    if args.action == "status":
        result = status(args.db, directory)
        print(
            f"db={result['db']} exists={result['exists']} "
            f"current={result['current']:03d} latest={result['latest']:03d} "
            f"pending={[f'{v:03d}' for v in result['pending']]}"
        )
        return 0
    if args.action == "up":
        versions = migrate_up(args.db, target=args.target, directory=directory)
        print("applied:", [f"{v:03d}" for v in versions] or "already current")
        return 0
    versions = migrate_down(
        args.db, target=args.target if args.target is not None else 0, directory=directory
    )
    print("rolled back:", [f"{v:03d}" for v in versions] or "nothing")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
