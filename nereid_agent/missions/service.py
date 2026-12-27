# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Mission intake service: persistence-before-execution and recovery.

The service owns the durable lifecycle; the delivery handler owns envelope
and transport concerns. All methods are framework-agnostic and safe to call
from tests with temporary SQLite databases and fake executors/providers.
"""
from __future__ import annotations

import logging
from typing import Any, Callable

from . import states
from .control import MissionControl
from .errors import MissionStateError
from .runner import MissionRunner, StepExecutor
from .store import MissionStore
from .validator import (
    canonical_mission_bytes,
    mission_hash,
    validate_mission,
)

logger = logging.getLogger(__name__)


class MissionService:
    def __init__(
        self,
        store: MissionStore,
        *,
        runner: MissionRunner | None = None,
        executor: StepExecutor | None = None,
        provider: Any = None,
        media_executor: Any = None,
        sleeper: Callable[[float], None] | None = None,
        run_immediately: bool = True,
        control: MissionControl | None = None,
    ) -> None:
        self.store = store
        self.run_immediately = run_immediately
        #: Optional ArtifactStore attached by main after migration 002 opens.
        self.artifact_store: Any = None
        # The control plane owns the in-process cancel events/active registry
        # and opens short-lived independent SQLite control connections.
        self.control = control or MissionControl.from_store(store)
        self._runner = runner or MissionRunner(
            store,
            executor=executor,
            provider=provider,
            media_executor=media_executor,
            sleeper=sleeper,
            control=self.control,
        )
        if runner is not None and getattr(runner, "control", None) is None:
            runner.control = self.control

    @classmethod
    def open(
        cls,
        db_path: str,
        *,
        provider: Any = None,
        executor: StepExecutor | None = None,
        media_executor: Any = None,
        sleeper: Callable[[float], None] | None = None,
        run_immediately: bool = True,
    ) -> "MissionService":
        return cls(
            MissionStore.open(db_path),
            provider=provider,
            executor=executor,
            media_executor=media_executor,
            sleeper=sleeper,
            run_immediately=run_immediately,
        )

    def close(self) -> None:
        # Control connections are short-lived per cancel request, so only the
        # main store connection needs closing here.
        self.store.close()

    # -- intake -----------------------------------------------------------
    def intake(
        self,
        raw_mission: dict[str, Any],
        *,
        message_id: str = "",
        idempotency_key: str = "",
        run: bool | None = None,
    ) -> dict[str, Any]:
        """Validate, persist exact canonical bytes, then optionally execute.

        Returns the structured status snapshot. Nothing is executed before
        the Mission row, steps and accepted/persisted events are durable.
        """
        with self.store.lock:
            return self._intake_locked(
                raw_mission,
                message_id=message_id,
                idempotency_key=idempotency_key,
                run=run,
            )

    def _intake_locked(
        self,
        raw_mission: dict[str, Any],
        *,
        message_id: str = "",
        idempotency_key: str = "",
        run: bool | None = None,
    ) -> dict[str, Any]:
        mission = validate_mission(raw_mission)
        canonical = canonical_mission_bytes(mission)
        digest = mission_hash(mission)
        normalized_steps = mission["_normalized_steps"]
        grant_id = str(mission["authorization"]["grant_id"])

        # Idempotent re-delivery of the same mission_id: return the existing
        # snapshot instead of inserting a duplicate primary key. Delivery-level
        # idempotency normally catches this first.
        existing = self.store.get_mission(mission["mission_id"])
        if existing is not None:
            if existing["canonical_hash"] != digest:
                raise MissionStateError(
                    f"mission_id {mission['mission_id']!r} already stored with a "
                    "different canonical hash"
                )
            return self.status(mission["mission_id"])

        self.store.insert_mission_with_steps(
            mission_id=mission["mission_id"],
            tenant_id=mission["tenant_id"],
            device_id=mission["device_id"],
            canonical_bytes=canonical,
            canonical_hash=digest,
            package={k: v for k, v in mission.items() if not k.startswith("_")},
            normalized_steps=normalized_steps,
            grant_id=grant_id,
            message_id=message_id,
            idempotency_key=idempotency_key,
        )
        # received + accepted journal/outbox rows were inserted atomically by
        # insert_mission_with_steps; persisted marks completion of the intake
        # transaction sequence before synchronous execution begins.
        self.store.add_event(
            mission["mission_id"], states.EVENT_PERSISTED, state=states.ACCEPTED
        )

        should_run = self.run_immediately if run is None else run
        if should_run:
            return self._runner.run(mission["mission_id"])
        return self.status(mission["mission_id"])

    # -- status / cancel --------------------------------------------------
    def status(self, mission_id: str, *, include_events: bool = False) -> dict[str, Any]:
        with self.store.lock:
            return self._status_locked(mission_id, include_events=include_events)

    def _status_locked(self, mission_id: str, *, include_events: bool = False) -> dict[str, Any]:
        mission = self.store.require_mission(mission_id)
        snapshot = self._runner.snapshot(mission_id)
        snapshot.update(
            {
                "tenant_id": mission["tenant_id"],
                "device_id": mission["device_id"],
                "grant_id": mission["grant_id"],
                "message_id": mission["message_id"],
                "idempotency_key": mission["idempotency_key"],
                "created_at": mission["created_at"],
                "updated_at": mission["updated_at"],
                "started_at": mission["started_at"],
                "finished_at": mission["finished_at"],
            }
        )
        if include_events:
            snapshot["events"] = self.store.list_events(mission_id)
        return snapshot

    def handle_status_body(self, body: dict[str, Any]) -> dict[str, Any]:
        mission_id = str((body or {}).get("mission_id", ""))
        if not mission_id:
            raise MissionStateError("mission_id is required")
        return self.status(mission_id, include_events=bool(body.get("include_events")))

    def cancel(self, mission_id: str, *, reason: str = "") -> dict[str, Any]:
        # Fast control plane: sets the in-process event and durably persists
        # cancel_requested through an independent short-lived SQLite
        # connection WITHOUT taking the runner-held store lock. This lets the
        # cancel HTTP call return promptly even while a blocking device call
        # is in flight. Unknown ids raise MissionNotFound here (404).
        control_snapshot = self.control.request_cancel(mission_id, reason)

        if self.control.is_active(mission_id):
            # A runner in this process owns the Mission. It observes the event
            # between steps/attempts (and wakes interruptible backoff), then
            # finalizes and runs best-effort navigation/locomotion compensation
            # on the runner thread after the active device call returns. The
            # cancel/HTTP thread must not run concurrent device compensation.
            if control_snapshot:
                control_snapshot["cancel_accepted"] = True
                control_snapshot["active_runner"] = True
                return control_snapshot
            # Event-only fallback: return the locked snapshot; the active
            # runner still finalizes via its own store connection.
            return self.status(mission_id)

        # No active in-process runner: preserve the immediate cooperative
        # finalize behaviour (including best-effort compensation) and the
        # existing synchronous cancel contract.
        with self.store.lock:
            mission = self.store.require_mission(mission_id)
            if mission["state"] in states.TERMINAL_STATES:
                return self._status_locked(mission_id)
            # The control plane already set the event and cancel flag/event;
            # ensure the in-process event is set for directly constructed
            # event-only controls too.
            self.control.event(mission_id).set()
            current = self.store.require_mission(mission_id)
            if current["state"] not in states.TERMINAL_STATES:
                self._runner._finalize_canceled(mission_id, current)  # noqa: SLF001
            return self._status_locked(mission_id)

    def handle_cancel_body(self, body: dict[str, Any]) -> dict[str, Any]:
        mission_id = str((body or {}).get("mission_id", ""))
        if not mission_id:
            raise MissionStateError("mission_id is required")
        return self.cancel(mission_id, reason=str(body.get("reason", "")))

    def run_mission(self, mission_id: str) -> dict[str, Any]:
        """Explicit execution/resume entry point (also for accepted Missions
        left unstarted by recovery)."""
        with self.store.lock:
            self.store.require_mission(mission_id)
            return self._runner.run(mission_id)

    # -- restart recovery -------------------------------------------------
    def recover_interrupted(self) -> dict[str, list[str]]:
        """Conservatively pause in-flight work after a process restart.

        Missions in ``started`` state may have an in-flight device command
        whose idempotency/status cannot be proven, so they are moved to
        ``safety_paused`` with
        :data:`states.RECOVERY_REASON` rather than blindly re-executed.
        Missions still ``accepted`` (never started) are returned as
        ``runnable`` for an explicit :meth:`run_mission` call; automatic
        startup resume is intentionally not performed.
        """
        with self.store.lock:
            return self._recover_interrupted_locked()

    def _recover_interrupted_locked(self) -> dict[str, list[str]]:
        paused: list[str] = []
        runnable: list[str] = []
        for mission in self.store.list_unfinished():
            mission_id = mission["mission_id"]
            if mission["state"] == states.STARTED:
                self.store.update_state(
                    mission_id,
                    states.SAFETY_PAUSED,
                    pause_reason=states.RECOVERY_REASON,
                    error_code="restart_recovery",
                    error_message=states.RECOVERY_REASON,
                )
                self.store.add_event(
                    mission_id,
                    states.EVENT_RECOVERY_PAUSED,
                    state=states.SAFETY_PAUSED,
                    payload={"reason": states.RECOVERY_REASON},
                )
                self.store.add_event(
                    mission_id,
                    states.EVENT_SAFETY_PAUSED,
                    state=states.SAFETY_PAUSED,
                    payload={"reason": states.RECOVERY_REASON},
                )
                paused.append(mission_id)
            elif mission["state"] == states.ACCEPTED:
                runnable.append(mission_id)
        return {"paused": paused, "runnable": runnable}
