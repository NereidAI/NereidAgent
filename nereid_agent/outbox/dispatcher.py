# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Explicit, stoppable background outbox/artifact dispatcher seam.

The dispatcher is never started implicitly by ``main.py``. A caller injects an
event transport and/or artifact uploader and calls :meth:`start` explicitly;
:meth:`stop` signals the stop event and joins the single worker thread so
tests and shutdown paths leave no leaked thread/timer. :meth:`run_once` is the
same deterministic pass exposed for explicit/manual replay and compatibility
with the existing ``replay_pending`` / ``dispatch_pending_artifacts`` APIs.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from .artifacts import (
    ArtifactRetentionPolicy,
    ArtifactStore,
    ArtifactUploader,
    sanitize_error_text,
)
from .events import EventOutboxStore, EventTransport

logger = logging.getLogger(__name__)


class OutboxDispatcher:
    """Drain artifact uploads and ordered events; explicitly start/stop."""

    def __init__(
        self,
        outbox: EventOutboxStore,
        *,
        artifact_store: ArtifactStore | None = None,
        transport: EventTransport | Any | None = None,
        uploader: ArtifactUploader | Any | None = None,
        interval_s: float = 1.0,
        max_events_per_pass: int = 100,
        max_artifacts_per_pass: int = 100,
        failure_backoff_base_s: float = 1.0,
        failure_backoff_max_s: float = 300.0,
        retention_policy: ArtifactRetentionPolicy | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if interval_s <= 0:
            raise ValueError("interval_s must be positive")
        if failure_backoff_base_s < 0 or failure_backoff_max_s < 0:
            raise ValueError("failure backoff values must be non-negative")
        self.outbox = outbox
        self.artifact_store = artifact_store
        self.transport = transport
        self.uploader = uploader
        self.interval_s = float(interval_s)
        self.max_events_per_pass = int(max_events_per_pass)
        self.max_artifacts_per_pass = int(max_artifacts_per_pass)
        self.failure_backoff_base_s = float(failure_backoff_base_s)
        self.failure_backoff_max_s = float(failure_backoff_max_s)
        self.retention_policy = retention_policy
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._stop_event = threading.Event()
        self._lifecycle_lock = threading.RLock()
        self._run_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._last_error = ""
        self._passes = 0

    @property
    def is_running(self) -> bool:
        with self._lifecycle_lock:
            return self._thread is not None and self._thread.is_alive()

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def passes(self) -> int:
        return self._passes

    def start(self) -> bool:
        """Explicitly start the single background worker (idempotent)."""
        if self.transport is None and self.uploader is None:
            raise ValueError(
                "OutboxDispatcher requires an injected transport and/or uploader"
            )
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop_event.clear()
            thread = threading.Thread(
                target=self._loop,
                name="nereidagent-outbox-dispatcher",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            return True

    def stop(self, timeout: float = 10.0) -> bool:
        """Signal stop and join the worker; returns True when no thread leaks."""
        with self._lifecycle_lock:
            thread = self._thread
        self._stop_event.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        stopped = thread is None or not thread.is_alive()
        return stopped

    def __enter__(self) -> "OutboxDispatcher":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    def _next_attempt_at(self, item: dict[str, Any], attempts: int) -> str:
        delay = min(
            self.failure_backoff_max_s,
            self.failure_backoff_base_s * float(2 ** max(0, attempts - 1)),
        )
        return (self._clock() + timedelta(seconds=delay)).isoformat()

    def run_once(self) -> dict[str, Any]:
        """One ordered pass: artifact upload first, then event drain."""
        with self._run_lock:
            result: dict[str, Any] = {}
            if self.artifact_store is not None and self.uploader is not None:
                result["artifacts"] = self.artifact_store.dispatch_pending_artifacts(
                    self.uploader, limit=self.max_artifacts_per_pass
                )
            if self.transport is not None:
                result["events"] = self.outbox.replay_pending(
                    self.transport,
                    limit=self.max_events_per_pass,
                    failure_next_attempt_at=self._next_attempt_at,
                )
            if (
                self.artifact_store is not None
                and self.retention_policy is not None
            ):
                result["cleanup"] = self.artifact_store.cleanup_uploaded_spool(
                    self.retention_policy
                )
            self._passes += 1
            return result

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.run_once()
                self._last_error = ""
            except Exception as exc:  # noqa: BLE001 - keep worker alive but back off
                self._last_error = sanitize_error_text(exc)
                logger.warning(
                    "outbox dispatcher pass failed: %s", self._last_error
                )
            # threading.Event.wait is interruptible; no timer/thread is left
            # behind on stop().
            self._stop_event.wait(self.interval_s)
