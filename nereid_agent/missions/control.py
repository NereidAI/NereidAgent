# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Process-local Mission control plane (prompt cancellation).

The synchronous runner executes inside the service's reentrant store lock for
the whole Mission, including blocking device calls. A cancel request therefore
must not take that lock: this class owns

1. a thread-safe in-process :class:`threading.Event` per Mission that the
   runner observes between steps/attempts and during interruptible backoff;
2. an active-run registry so the service knows whether a runner in this
   process will perform cancellation/finalization itself;
3. a **short-lived independent SQLite control connection** per persisted
   cancel request. WAL plus ``busy_timeout`` let this connection commit the
   ``cancel_requested`` flag/event while the runner thread is blocked inside a
   device call; the locked main connection is never touched by the cancel
   thread.

Cancellation signaling is cooperative: an in-flight device call cannot be
interrupted, but the runner observes the event as soon as that call returns
and runs the existing best-effort ``navigation.cancel`` /
``locomotion.stop`` compensation itself.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Any, Callable

from . import states
from .store import MissionStore, snapshot_mission

logger = logging.getLogger(__name__)


class MissionControl:
    def __init__(
        self,
        *,
        db_path: str | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db_path = str(db_path) if db_path else None
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._events: dict[str, threading.Event] = {}
        self._active: set[str] = set()

    @classmethod
    def from_store(cls, store: MissionStore) -> "MissionControl":
        """Bind the control plane to the same SQLite file as ``store``.

        When the store was built from a raw connection without a path (unit
        construction), the control plane is event-only and the service falls
        back to the locked main connection for persistence.
        """
        return cls(db_path=getattr(store, "db_path", None), clock=store._clock)  # noqa: SLF001

    # -- in-process events ------------------------------------------------
    def event(self, mission_id: str) -> threading.Event:
        """Return the sticky cancel event, creating it on first use."""
        with self._lock:
            event = self._events.get(mission_id)
            if event is None:
                event = threading.Event()
                self._events[mission_id] = event
            return event

    def is_cancel_set(self, mission_id: str) -> bool:
        with self._lock:
            event = self._events.get(mission_id)
            return bool(event is not None and event.is_set())

    def mark_active(self, mission_id: str) -> None:
        with self._lock:
            self._active.add(mission_id)

    def mark_inactive(self, mission_id: str) -> None:
        with self._lock:
            self._active.discard(mission_id)

    def is_active(self, mission_id: str) -> bool:
        with self._lock:
            return mission_id in self._active

    # -- persisted control entry point ------------------------------------
    def request_cancel(self, mission_id: str, reason: str = "") -> dict[str, Any]:
        """Signal cancellation promptly and durably.

        Sets the in-process event first (wakes interruptible backoff), then
        opens a short-lived independent SQLite connection to validate the
        Mission and persist ``cancel_requested`` plus the event journal row.

        Returns a current structured snapshot read through that control
        connection. Raises :class:`MissionNotFound` for an unknown id without
        waiting on the runner lock.
        """
        if not self._db_path:
            # Event-only fallback (raw-connection unit construction): wake
            # the runner immediately; the service persists via the main store.
            self.event(mission_id).set()
            return {}

        from .migrate import connect as connect_sqlite

        conn = connect_sqlite(self._db_path)
        try:
            control_store = MissionStore(
                conn, clock=self._clock, db_path=self._db_path
            )
            mission = control_store.require_mission(mission_id)
            if mission["state"] not in states.TERMINAL_STATES:
                # Durable flag FIRST: the in-process event wakes a backing-off
                # runner instantly, so the committed flag must already be
                # visible to avoid a finalize race that leaves it at zero.
                if not mission["cancel_requested"]:
                    control_store.set_cancel_requested(mission_id)
                control_store.add_event(
                    mission_id,
                    states.EVENT_CANCEL_REQUESTED,
                    step_id="",
                    payload={"reason": reason, "via": "control_plane"},
                )
            snapshot = snapshot_mission(control_store, mission_id)
        finally:
            conn.close()

        # Wake the runner only after the durable commit is visible.
        self.event(mission_id).set()
        return snapshot
