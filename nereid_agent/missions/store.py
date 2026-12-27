# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""SQLite persistence for durable Missions and delivery idempotency.

The store holds structured state only (see the 2026-12-27 storage-boundary
addendum): canonical Mission JSON/hash, steps, append-only attempts/results,
the event journal and bounded delivery responses. Media bytes are never
stored here.

The store does not run migrations itself; use
``python -m nereid_agent.missions.migrate up --db <path>`` or call
:func:`nereid_agent.missions.migrate.migrate_up` on a temp database in tests.

Retention boundary (2026-12-27 addendum)
-----------------------------------------
This slice intentionally ships no cleaner. The recommended retention boundary
is: terminal missions (``completed``/``partial``/``failed``/``canceled``/
``expired``) and their steps/attempts/events plus delivered idempotency rows
are retained for the audit/evidence window (suggested 90 days, operator policy);
``safety_paused`` rows are retained until reconciled and are never purged by
age alone. The future hook belongs on this class as
``MissionStore.purge_terminal(older_than, keep_unacknowledged=True)`` (delete
attempts/events/steps then the mission in one transaction; skip missions still
referenced by unacknowledged ``delivery_messages``/future outbox rows). The
later durable outbox slice should add its compaction next to that hook and
archive media artifacts from the filesystem spool independently.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Callable

from ..outbox.events import EventOutboxStore
from .errors import MigrationError, MissionNotFound
from .outbox_mapping import build_mission_event_envelope
from . import states


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _loads(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


class MissionStore:
    """Thin data-access object over the migrated SQLite schema."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        clock: Callable[[], datetime] | None = None,
        db_path: str | None = None,
    ) -> None:
        self.conn = conn
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        #: Path of the backing SQLite file when known. The cancel control
        #: plane opens its own short-lived connection to this path so it is
        #: never blocked by the runner-held main store lock.
        self.db_path = str(db_path) if db_path else None
        #: Serializes all use of the shared connection across route/runner
        #: threads. Reentrant so service-level critical sections can call
        #: store methods that rely on the same lock in future.
        self.lock = threading.RLock()
        # Same connection/lock so mission_events journal rows and event_outbox
        # rows commit atomically. The outbox package has no reverse import of
        # this store module.
        self.outbox = EventOutboxStore(
            conn, clock=clock, lock=self.lock, db_path=self.db_path
        )

    # -- construction -----------------------------------------------------
    @classmethod
    def open(cls, db_path: str, *, clock: Callable[[], datetime] | None = None) -> "MissionStore":
        """Open an already-migrated database; refuse a missing/old schema."""
        # Lazy import so `python -m nereid_agent.missions.migrate` does not
        # import its own target module during package initialisation.
        from .migrate import connect as connect_sqlite
        from .migrate import status as migration_status

        report = migration_status(db_path)
        if not report["exists"]:
            raise MigrationError(
                f"mission database {db_path!r} does not exist; run: "
                f"python -m nereid_agent.missions.migrate up --db {db_path}"
            )
        if report["needs_migration"]:
            raise MigrationError(
                f"mission database {db_path!r} is at version "
                f"{report['current']:03d} but code expects {report['latest']:03d}; "
                "run: python -m nereid_agent.missions.migrate up --db "
                f"{db_path}"
            )
        return cls(connect_sqlite(db_path), clock=clock, db_path=str(db_path))

    def close(self) -> None:
        self.conn.close()

    def _ts(self) -> str:
        return self._clock().isoformat()

    # -- missions ---------------------------------------------------------
    def insert_mission_with_steps(
        self,
        *,
        mission_id: str,
        tenant_id: str,
        device_id: str,
        canonical_bytes: bytes,
        canonical_hash: str,
        package: dict[str, Any],
        normalized_steps: list[dict[str, Any]],
        grant_id: str,
        message_id: str,
        idempotency_key: str,
    ) -> None:
        now = self._ts()
        self.conn.execute(
            """
            INSERT INTO missions (
                mission_id, tenant_id, device_id, state,
                canonical_bytes, canonical_hash, mission_json,
                correlation_json, authorization_json, budget_json, policy_json,
                grant_id, message_id, idempotency_key,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mission_id,
                tenant_id,
                device_id,
                states.ACCEPTED,
                canonical_bytes,
                canonical_hash,
                canonical_bytes.decode("utf-8"),
                _dumps(package.get("correlation", {})),
                _dumps(package.get("authorization", {})),
                _dumps(package.get("budget", {})),
                _dumps(package.get("policy", {})),
                grant_id,
                message_id,
                idempotency_key,
                now,
                now,
            ),
        )
        for ordinal, step in enumerate(normalized_steps):
            self.conn.execute(
                """
                INSERT INTO mission_steps (
                    mission_id, step_id, ordinal, capability, risk,
                    params_json, timeout_s, retry_json, on_failure,
                    artifacts_json, state, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mission_id,
                    step["step_id"],
                    ordinal,
                    step["capability"],
                    step["risk"],
                    _dumps(step["params"]),
                    step["timeout_s"],
                    _dumps(step["retry"]),
                    step["on_failure"],
                    _dumps(step["artifacts"]),
                    states.STEP_PENDING,
                    now,
                ),
            )
        # The Mission row, initial journal rows and their durable outbox
        # events commit together. This closes the crash window where a Mission
        # was visible but no accepted/received event had been persisted.
        self.add_event(
            mission_id,
            states.EVENT_RECEIVED,
            state=states.RECEIVED,
            payload={"message_id": message_id, "idempotency_key": idempotency_key},
            commit=False,
        )
        self.add_event(
            mission_id,
            states.EVENT_ACCEPTED,
            state=states.ACCEPTED,
            payload={"mission_hash": canonical_hash, "steps": len(normalized_steps)},
            commit=False,
        )
        self.conn.commit()

    @staticmethod
    def _mission_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        item = dict(row)
        # Merge the exact accepted package (deadline, issued_at, issued_by,
        # steps, ...) underneath the mutable column values so DB state such as
        # state/calls_used always wins over the persisted package snapshot.
        package = _loads(item.get("mission_json"), {})
        if isinstance(package, dict):
            merged = dict(package)
            merged.update(item)
            item = merged
        for key, default in (
            ("correlation_json", {}),
            ("authorization_json", {}),
            ("budget_json", {}),
            ("policy_json", {}),
        ):
            item[key.removesuffix("_json")] = _loads(item.pop(key), default)
        item["cancel_requested"] = bool(item.get("cancel_requested"))
        return item

    def get_mission(self, mission_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM missions WHERE mission_id = ?", (mission_id,)
        ).fetchone()
        return self._mission_row(row)

    def require_mission(self, mission_id: str) -> dict[str, Any]:
        mission = self.get_mission(mission_id)
        if mission is None:
            raise MissionNotFound(f"unknown mission {mission_id!r}")
        return mission

    def list_missions(self, state: str | None = None) -> list[dict[str, Any]]:
        if state is None:
            rows = self.conn.execute(
                "SELECT * FROM missions ORDER BY created_at"
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM missions WHERE state = ? ORDER BY created_at", (state,)
            ).fetchall()
        return [m for m in (self._mission_row(r) for r in rows) if m is not None]

    def list_unfinished(self) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in states.UNFINISHED_STATES)
        rows = self.conn.execute(
            f"SELECT * FROM missions WHERE state IN ({placeholders}) "
            "ORDER BY updated_at",
            tuple(sorted(states.UNFINISHED_STATES)),
        ).fetchall()
        return [m for m in (self._mission_row(r) for r in rows) if m is not None]

    def update_state(
        self,
        mission_id: str,
        state: str,
        *,
        error_code: str = "",
        error_message: str = "",
        pause_reason: str | None = None,
        mark_started: bool = False,
        mark_finished: bool = False,
    ) -> None:
        sets = ["state = ?", "updated_at = ?", "last_error_code = ?", "last_error_message = ?"]
        params: list[Any] = [state, self._ts(), error_code, error_message]
        if pause_reason is not None:
            sets.append("pause_reason = ?")
            params.append(pause_reason)
        if mark_started:
            sets.append("started_at = COALESCE(started_at, ?)")
            params.append(self._ts())
        if mark_finished:
            sets.append("finished_at = ?")
            params.append(self._ts())
        params.append(mission_id)
        self.conn.execute(f"UPDATE missions SET {', '.join(sets)} WHERE mission_id = ?", params)
        self.conn.commit()

    def set_cancel_requested(self, mission_id: str) -> None:
        self.conn.execute(
            "UPDATE missions SET cancel_requested = 1, updated_at = ? WHERE mission_id = ?",
            (self._ts(), mission_id),
        )
        self.conn.commit()

    def cancel_requested(self, mission_id: str) -> bool:
        row = self.conn.execute(
            "SELECT cancel_requested FROM missions WHERE mission_id = ?", (mission_id,)
        ).fetchone()
        return bool(row and row["cancel_requested"])

    def increment_calls(self, mission_id: str) -> int:
        row = self.conn.execute(
            "UPDATE missions SET calls_used = calls_used + 1, updated_at = ? "
            "WHERE mission_id = ? RETURNING calls_used",
            (self._ts(), mission_id),
        ).fetchone()
        self.conn.commit()
        return int(row["calls_used"])

    # -- steps and attempts ----------------------------------------------
    def list_steps(self, mission_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM mission_steps WHERE mission_id = ? ORDER BY ordinal",
            (mission_id,),
        ).fetchall()
        result = []
        for row in rows:
            step = dict(row)
            step["params"] = _loads(step.pop("params_json"), {})
            step["retry"] = _loads(step.pop("retry_json"), {})
            step["artifacts"] = _loads(step.pop("artifacts_json"), [])
            step["result"] = _loads(step.pop("result_json"), None)
            result.append(step)
        return result

    def get_step(self, mission_id: str, step_id: str) -> dict[str, Any] | None:
        for step in self.list_steps(mission_id):
            if step["step_id"] == step_id:
                return step
        return None

    def update_step(
        self,
        mission_id: str,
        step_id: str,
        *,
        state: str,
        attempts: int | None = None,
        last_error: str = "",
        result: Any = None,
    ) -> None:
        sets = ["state = ?", "updated_at = ?", "last_error = ?"]
        params: list[Any] = [state, self._ts(), last_error]
        if attempts is not None:
            sets.append("attempts = ?")
            params.append(attempts)
        if result is not None:
            sets.append("result_json = ?")
            params.append(_dumps(result))
        params.extend([mission_id, step_id])
        self.conn.execute(
            f"UPDATE mission_steps SET {', '.join(sets)} "
            "WHERE mission_id = ? AND step_id = ?",
            params,
        )
        self.conn.commit()

    def add_attempt(
        self,
        mission_id: str,
        step_id: str,
        attempt_no: int,
        state: str,
        *,
        error_code: str = "",
        error_message: str = "",
        result: Any = None,
        started_at: str | None = None,
        finished_at: str | None = None,
    ) -> int:
        cur = self.conn.execute(
            """
            INSERT INTO mission_step_attempts (
                mission_id, step_id, attempt_no, state,
                error_code, error_message, result_json, started_at, finished_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                mission_id,
                step_id,
                attempt_no,
                state,
                error_code,
                error_message,
                _dumps(result) if result is not None else None,
                started_at or self._ts(),
                finished_at,
            ),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def list_attempts(self, mission_id: str, step_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM mission_step_attempts WHERE mission_id = ? AND step_id = ? "
            "ORDER BY attempt_no, id",
            (mission_id, step_id),
        ).fetchall()
        attempts = []
        for row in rows:
            item = dict(row)
            item["result"] = _loads(item.pop("result_json"), None)
            attempts.append(item)
        return attempts

    # -- events -----------------------------------------------------------
    def add_event(
        self,
        mission_id: str,
        event_type: str,
        *,
        state: str = "",
        step_id: str = "",
        payload: dict[str, Any] | None = None,
        commit: bool = True,
    ) -> int:
        payload = payload or {}
        occurred_at = self._ts()
        with self.lock:
            cur = self.conn.execute(
                """
                INSERT INTO mission_events
                    (mission_id, event_type, state, step_id, payload_json, occurred_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    mission_id,
                    event_type,
                    state,
                    step_id,
                    _dumps(payload),
                    occurred_at,
                ),
            )
            journal_seq = int(cur.lastrowid)
            envelope = build_mission_event_envelope(
                self,
                journal_seq=journal_seq,
                mission_id=mission_id,
                internal_type=event_type,
                state=state,
                step_id=step_id,
                payload=payload,
                occurred_at=occurred_at,
            )
            if envelope is not None:
                # commit=False keeps journal + outbox in the same transaction.
                self.outbox.append_event(envelope, commit=False)
            if commit:
                self.conn.commit()
            return journal_seq

    def list_events(self, mission_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM mission_events WHERE mission_id = ? ORDER BY seq",
            (mission_id,),
        ).fetchall()
        events = []
        for row in rows:
            item = dict(row)
            item["payload"] = _loads(item.pop("payload_json"), {})
            events.append(item)
        return events

    # -- delivery idempotency --------------------------------------------
    def save_delivery(
        self,
        *,
        message_id: str,
        idempotency_key: str,
        tenant_id: str,
        operation: str,
        payload_hash: str,
        status_code: int,
        response: dict[str, Any],
        mission_id: str = "",
        plan_id: str = "",
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO delivery_messages (
                message_id, idempotency_key, tenant_id, operation, payload_hash,
                status_code, response_json, mission_id, plan_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                message_id,
                idempotency_key,
                tenant_id,
                operation,
                payload_hash,
                status_code,
                _dumps(response),
                mission_id,
                plan_id,
                self._ts(),
            ),
        )
        self.conn.commit()

    @staticmethod
    def _delivery_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        item = dict(row)
        item["response"] = _loads(item.pop("response_json"), {})
        return item

    def find_delivery_by_message(self, message_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM delivery_messages WHERE message_id = ?", (message_id,)
        ).fetchone()
        return self._delivery_row(row)

    def find_delivery_by_idempotency_key(self, idempotency_key: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM delivery_messages WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        return self._delivery_row(row)


def snapshot_mission(store: "MissionStore", mission_id: str) -> dict[str, Any]:
    """Build the structured runner snapshot from any store handle.

    Shared by the main runner (locked main connection) and the cancel
    control plane (its short-lived independent connection), so a cancel
    response never has to wait for the runner-held lock.
    """
    mission = store.require_mission(mission_id)
    return {
        "mission_id": mission_id,
        "state": mission["state"],
        "canonical_hash": mission["canonical_hash"],
        "calls_used": mission["calls_used"],
        "cancel_requested": mission["cancel_requested"],
        "pause_reason": mission["pause_reason"],
        "last_error_code": mission["last_error_code"],
        "last_error_message": mission["last_error_message"],
        "steps": [
            {
                "step_id": s["step_id"],
                "capability": s["capability"],
                "state": s["state"],
                "attempts": s["attempts"],
                "last_error": s["last_error"],
            }
            for s in store.list_steps(mission_id)
        ],
    }
