# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Stoppable outbox/artifact dispatcher: ordering, backoff, recovery, stop."""
from __future__ import annotations

import hashlib
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from nereid_agent.missions.migrate import connect, migrate_up
from nereid_agent.missions.store import MissionStore
from nereid_agent.outbox import (
    ArtifactRetentionPolicy,
    ArtifactStore,
    EventOutboxStore,
    OutboxDispatcher,
)


def _event(event_id: str, mission_id: str = "m1", event_type: str = "mission.started"):
    return {
        "event_id": event_id,
        "event_type": event_type,
        "source": {"product": "nereidagent", "device_id": "dog-1", "edge_id": "edge-1"},
        "tenant_id": "tenant-test",
        "correlation": {"mission_id": mission_id},
        "mission_id": mission_id,
    }


class FakeTransport:
    def __init__(self, fail_event_ids: set[str] | None = None):
        self.fail_event_ids = fail_event_ids or set()
        self.sent: list[dict] = []
        self.attempts: dict[str, int] = {}
        self.sent_event = threading.Event()

    def send(self, event: dict) -> None:
        event_id = event["event_id"]
        self.attempts[event_id] = self.attempts.get(event_id, 0) + 1
        if event_id in self.fail_event_ids:
            raise RuntimeError("transport unavailable")
        self.sent.append(event)
        self.sent_event.set()


class FakeLinkUploader:
    def __init__(self, fail_times: int = 0):
        self.fail_times = fail_times
        self.calls: list[str] = []

    def upload(self, manifest, file_obj):  # noqa: ANN001
        artifact_id = manifest["artifact_id"]
        self.calls.append(artifact_id)
        data = file_obj.read()
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("temporary link outage")
        return {
            "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
            "storage_provider": "fake-link",
            "storage_key": f"tenants/tenant-test/artifacts/{artifact_id}",
            "upload_id": f"upload-{artifact_id}",
            "chunk_size": 4096,
            "received_chunks": [0],
        }


def _artifact_store(tmp_path, clock=None):
    db = tmp_path / "missions.db"
    migrate_up(db)
    store = MissionStore.open(str(db), clock=clock)
    artifact_store = ArtifactStore(
        store.conn, tmp_path / "spool", lock=store.lock, outbox=store.outbox, clock=clock
    )
    artifact_store.store_bytes(
        b"dispatcher-artifact-bytes",
        artifact_id="art-dispatch",
        tenant_id="tenant-test",
        device_id="dog-1",
        edge_id="edge-1",
        kind="image",
        content_type="image/png",
        correlation={"mission_id": "m1", "step_id": "shot"},
        mission_id="m1",
        step_id="shot",
    )
    return store, artifact_store


def test_run_once_uploads_artifact_then_drains_ordered_events(tmp_path):
    store, artifact_store = _artifact_store(tmp_path)
    store.outbox.append_event(_event("e1", event_type="mission.started"))
    store.outbox.append_event(_event("e2", event_type="mission.step.succeeded"))
    transport = FakeTransport()
    uploader = FakeLinkUploader()
    dispatcher = OutboxDispatcher(
        store.outbox,
        artifact_store=artifact_store,
        transport=transport,
        uploader=uploader,
        interval_s=0.05,
    )

    result = dispatcher.run_once()
    assert result["artifacts"]["succeeded"] == ["art-dispatch"]
    assert result["events"]["failed_count"] == 0
    assert [e["event_id"] for e in transport.sent[:2]] == ["e1", "e2"]
    assert transport.sent[-1]["event_type"] == "artifact.available"
    assert transport.sent[-1]["artifact_refs"][0]["artifact_id"] == "art-dispatch"
    assert transport.sent[-1]["artifact_refs"][0]["storage_status"] == "available"
    # Explicit Python API compatibility remains intact.
    assert store.outbox.replay_pending(transport)["claimed"] == 0


def test_dispatcher_failure_backoff_and_artifact_events_after_restart(tmp_path):
    current = [datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc)]
    store, artifact_store = _artifact_store(tmp_path, clock=lambda: current[0])
    store.outbox.append_event(_event("e1", event_type="mission.started"))
    store.outbox.append_event(_event("e2", event_type="mission.step.succeeded"))
    transport = FakeTransport(fail_event_ids={"e1"})
    uploader = FakeLinkUploader(fail_times=1)
    dispatcher = OutboxDispatcher(
        store.outbox,
        artifact_store=artifact_store,
        transport=transport,
        uploader=uploader,
        failure_backoff_base_s=10.0,
        failure_backoff_max_s=60.0,
        clock=lambda: current[0],
        interval_s=0.05,
    )

    first = dispatcher.run_once()
    assert first["artifacts"]["failed_count"] == 1
    assert first["events"]["failed_count"] == 1
    row = artifact_store.get_row("art-dispatch")
    assert row["storage_status"] == "failed"
    assert row["last_error"] == "temporary link outage"
    failed_event_row = store.outbox.list_for_aggregate("mission:m1")[-1]
    assert failed_event_row["event"]["event_type"] == "artifact.upload_failed"
    assert failed_event_row["status"] == "pending"
    # e2 is blocked behind failed e1; e1's next attempt waits for the backoff.
    e1 = store.outbox.get_by_event_id("e1")
    assert e1["status"] == "failed"
    assert e1["available_at"] > current[0].isoformat()
    assert transport.sent == []

    # Restart recovery: reopen the DB/spool and reclaim stale leased rows.
    current[0] += timedelta(seconds=11)
    reopened_store = EventOutboxStore(connect(tmp_path / "missions.db"), clock=lambda: current[0], db_path=str(tmp_path / "missions.db"), lease_duration_s=0)
    reopened_artifacts = ArtifactStore(
        reopened_store.conn,
        tmp_path / "spool",
        clock=lambda: current[0],
        lock=reopened_store.lock,
        outbox=reopened_store,
        lease_duration_s=0,
    )
    # Simulate a crashed upload claim with a stale lease.
    with reopened_artifacts.lock:
        reopened_artifacts.conn.execute(
            "UPDATE artifacts SET storage_status='uploading', leased_at=? "
            "WHERE artifact_id='art-dispatch'",
            ("2000-01-01T00:00:00+00:00",),
        )
        reopened_artifacts.conn.commit()
    transport.fail_event_ids.clear()
    restarted = OutboxDispatcher(
        reopened_store,
        artifact_store=reopened_artifacts,
        transport=transport,
        uploader=uploader,
        failure_backoff_base_s=10.0,
        failure_backoff_max_s=60.0,
        clock=lambda: current[0],
        interval_s=0.05,
    )
    second = restarted.run_once()
    assert second["artifacts"]["succeeded"] == ["art-dispatch"]
    assert second["events"]["acked_count"] >= 3
    sent_types = [e["event_type"] for e in transport.sent]
    assert sent_types[-1] == "artifact.available"
    assert "e1" in [e["event_id"] for e in transport.sent]
    assert "e2" in [e["event_id"] for e in transport.sent]
    # Upload success/failure events arrived in per-aggregate sequence order.
    assert sent_types.index("artifact.upload_failed") < sent_types.index("artifact.available")


def test_dispatcher_start_is_explicit_stoppable_and_leaves_no_thread(tmp_path):
    store, _ = _artifact_store(tmp_path)
    store.outbox.append_event(_event("e-loop", event_type="mission.started"))
    transport = FakeTransport()
    # Long interval proves stop() wakes the wait instead of waiting 60s.
    dispatcher = OutboxDispatcher(
        store.outbox,
        transport=transport,
        interval_s=60.0,
    )
    with pytest.raises(ValueError):
        OutboxDispatcher(store.outbox, interval_s=0.1).start()

    assert dispatcher.start() is True
    assert dispatcher.is_running is True
    assert transport.sent_event.wait(timeout=2.0), "worker never drained the event"
    assert dispatcher.start() is False  # idempotent while running
    started = time.monotonic()
    assert dispatcher.stop(timeout=2.0) is True
    assert time.monotonic() - started < 2.0
    assert dispatcher.is_running is False
    names = [t.name for t in threading.enumerate()]
    assert "nereidagent-outbox-dispatcher" not in names
    assert [e["event_id"] for e in transport.sent] == ["e-loop"]

    # Context manager exposes the same explicit start/stop contract.
    with OutboxDispatcher(store.outbox, transport=transport, interval_s=0.05):
        assert True
    assert "nereidagent-outbox-dispatcher" not in [
        t.name for t in threading.enumerate()
    ]


def test_dispatcher_can_run_retention_cleanup_pass(tmp_path):
    current = [datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc)]
    store, artifact_store = _artifact_store(tmp_path, clock=lambda: current[0])
    artifact_store.dispatch_pending_artifacts(FakeLinkUploader())
    current[0] += timedelta(days=10)
    policy = ArtifactRetentionPolicy(
        standard_seconds=7 * 86400, evidence_seconds=90 * 86400, ephemeral_seconds=86400
    )
    dispatcher = OutboxDispatcher(
        store.outbox,
        artifact_store=artifact_store,
        retention_policy=policy,
        clock=lambda: current[0],
    )
    result = dispatcher.run_once()
    assert result["cleanup"]["removed"] == ["art-dispatch"]
    assert not (tmp_path / "spool" / "art-dispatch").exists()
    # Metadata survives for audit/event references.
    assert artifact_store.get_manifest("art-dispatch")["storage"]["status"] == "available"
