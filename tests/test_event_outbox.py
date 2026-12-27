# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Ordered durable event outbox, replay/idempotency and contract parity."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from mission_support import FakeExecutor, make_mission, migrated_store

from nereid_agent.missions.service import MissionService
from nereid_agent.outbox import EventConflict, EventOutboxStore, OutboxError
from nereid_agent.outbox.events import EVENT_TYPES, EVENT_VERSION
from nereid_agent.missions.migrate import connect, migrate_up

PILOT_EVENT_SCHEMA = (
    Path(__file__).resolve().parents[2]
    / "NereidPilot"
    / "contracts"
    / "capabilities"
    / "agent-event-v1.schema.json"
)


def _store(tmp_path, name: str = "events.db") -> EventOutboxStore:
    db = tmp_path / name
    migrate_up(db)
    return EventOutboxStore(connect(db), db_path=str(db))


def _event(event_type: str = "mission.started", **overrides):
    event = {
        "event_type": event_type,
        "source": {"product": "nereidagent", "device_id": "dog-1", "edge_id": "edge-1"},
        "tenant_id": "tenant-test",
        "correlation": {"mission_id": "m1"},
        "mission_id": "m1",
    }
    event.update(overrides)
    return event


class FakeTransport:
    def __init__(self, fail_times: int = 0, fail_event_ids: set[str] | None = None):
        self.sent: list[dict] = []
        self.fail_times = fail_times
        self.fail_event_ids = fail_event_ids or set()
        self.attempts: dict[str, int] = {}

    def send(self, event: dict) -> None:
        event_id = event["event_id"]
        self.attempts[event_id] = self.attempts.get(event_id, 0) + 1
        self.sent.append(event)
        if event_id in self.fail_event_ids:
            raise RuntimeError("transport unavailable")
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("temporary transport failure")


def test_monotonic_seq_is_per_aggregate(tmp_path):
    store = _store(tmp_path)
    a1 = store.append_event(_event(event_id="e-a1"))
    a2 = store.append_event(_event(event_id="e-a2"))
    b1 = store.append_event(_event(event_id="e-b1", mission_id="m2", correlation={"mission_id": "m2"}))

    assert a1["aggregate_key"] == "mission:m1"
    assert (a1["seq"], a2["seq"]) == (1, 2)
    assert b1["aggregate_key"] == "mission:m2"
    assert b1["seq"] == 1

    agent_event = store.append_event(
        _event(event_id="e-agent", mission_id="", correlation={})
    )
    assert agent_event["aggregate_key"] == "agent:edge-1"
    assert agent_event["seq"] == 1


def test_duplicate_event_id_returns_existing_and_conflicting_body_rejected(tmp_path):
    store = _store(tmp_path)
    same = dict(
        event_id="dup-1",
        state="started",
        occurred_at="2026-12-27T08:00:00+08:00",
    )
    first = store.append_event(_event(**same))
    repeated = store.append_event(_event(**same))
    assert repeated["id"] == first["id"]
    assert repeated["seq"] == first["seq"]

    with pytest.raises(EventConflict, match="different body"):
        store.append_event(_event(event_id="dup-1", state="completed"))

    rows = store.list_for_aggregate("mission:m1")
    assert len(rows) == 1


def test_claim_ack_is_ordered_per_aggregate(tmp_path):
    store = _store(tmp_path)
    store.append_event(_event(event_id="e1"))
    store.append_event(_event(event_id="e2"))

    claimed = store.claim_pending(limit=10)
    assert [r["event_id"] for r in claimed] == ["e1"]
    # A leased unacked head blocks the later event in the same aggregate.
    assert store.claim_pending(limit=10) == []

    store.mark_acked("e1")
    claimed = store.claim_pending(limit=10)
    assert [r["event_id"] for r in claimed] == ["e2"]


def test_failed_ordered_event_blocks_later_until_retry_succeeds(tmp_path):
    store = _store(tmp_path)
    store.append_event(_event(event_id="e1"))
    store.append_event(_event(event_id="e2"))
    transport = FakeTransport(fail_event_ids={"e1"})

    result = store.replay_pending(transport)
    assert result["failed_count"] == 1
    assert [e["event_id"] for e in transport.sent] == ["e1"]

    # e2 must not be claimed behind the failed e1.
    assert store.list_pending()[0]["event_id"] == "e1"
    transport.fail_event_ids.clear()
    result = store.replay_pending(transport)
    # A successful head releases the next ordered event within the same drain.
    assert result["acked"] == ["e1", "e2"]
    assert [e["event_id"] for e in transport.sent] == ["e1", "e1", "e2"]


def test_replay_retries_transient_failures_and_ack_is_idempotent(tmp_path):
    store = _store(tmp_path)
    store.append_event(_event(event_id="e1"))
    transport = FakeTransport(fail_times=2)

    first = store.replay_pending(transport)
    assert first["failed_count"] == 1
    second = store.replay_pending(transport)
    assert second["failed_count"] == 1
    third = store.replay_pending(transport)
    assert third["acked"] == ["e1"]

    # Acked events are never sent again.
    assert store.replay_pending(transport)["claimed"] == 0
    assert transport.attempts["e1"] == 3


def test_pending_events_survive_a_new_store_connection(tmp_path):
    db = tmp_path / "restart.db"
    migrate_up(db)
    store = EventOutboxStore(connect(db), db_path=str(db))
    store.append_event(_event(event_id="durable-1"))
    store.close()

    reopened = EventOutboxStore(connect(db), db_path=str(db))
    pending = reopened.list_pending()
    assert len(pending) == 1
    assert pending[0]["event_id"] == "durable-1"
    assert pending[0]["event"]["event_version"] == EVENT_VERSION


def test_stale_leased_event_is_reclaimed_after_restart(tmp_path):
    db = tmp_path / "leased.db"
    migrate_up(db)
    store = EventOutboxStore(connect(db), db_path=str(db))
    store.append_event(_event(event_id="leased-1"))
    assert [r["event_id"] for r in store.claim_pending()] == ["leased-1"]
    store.close()

    # A crashed dispatcher left the row "leased". A new process with an expired
    # lease reclaims and acknowledges it instead of dropping the event.
    reopened = EventOutboxStore(connect(db), db_path=str(db), lease_duration_s=0)
    transport = FakeTransport()
    result = reopened.replay_pending(transport)
    assert result["acked"] == ["leased-1"]
    assert [e["event_id"] for e in transport.sent] == ["leased-1"]


def test_inline_bytes_and_oversized_events_are_rejected(tmp_path):
    store = _store(tmp_path)
    with pytest.raises(OutboxError, match="inline byte"):
        store.append_event(_event(event_id="bad-bytes", content_base64="AAAA"))

    with pytest.raises(OutboxError, match="over the"):
        store.append_event(_event(event_id="too-big", note="x" * 70_000))


def test_mission_lifecycle_journal_and_outbox_commit_together_and_replay_once(tmp_path):
    store = migrated_store(tmp_path)
    service = MissionService(store, executor=FakeExecutor({"ok": True}))
    snapshot = service.intake(make_mission())
    assert snapshot["state"] == "completed"

    rows = store.outbox.list_for_aggregate("mission:mission-test-001")
    types = [row["event"]["event_type"] for row in rows]
    assert types == [
        "agent.accepted",
        "mission.accepted",
        "mission.persisted",
        "mission.started",
        "mission.step.started",
        "mission.step.succeeded",
        "mission.completed",
    ]
    assert [row["seq"] for row in rows] == list(range(1, len(rows) + 1))
    for row in rows:
        event = row["event"]
        uuid.UUID(event["event_id"])  # stable persisted UUID string
        assert event["mission_id"] == "mission-test-001"
        assert event["source"]["device_id"] == "dog-1"
        assert event["tenant_id"] == "tenant-test"
        assert event["canonical_hash"]
        assert event["correlation"]["job_id"] == "job-test-001"

    succeeded = next(r for r in rows if r["event"]["event_type"] == "mission.step.succeeded")
    assert succeeded["event"]["step_id"] == "s1-battery"
    assert succeeded["event"]["capability"] == "status.battery"
    assert succeeded["event"]["risk"] == "read"
    assert succeeded["event"]["result"] == {"ok": True}

    transport = FakeTransport()
    first = store.outbox.replay_pending(transport)
    assert first["acked_count"] == len(rows)
    assert [e["event_id"] for e in transport.sent] == [r["event_id"] for r in rows]

    second = store.outbox.replay_pending(transport)
    assert second["claimed"] == 0
    assert len(transport.sent) == len(rows)


@pytest.mark.skipif(not PILOT_EVENT_SCHEMA.exists(), reason="Pilot sibling checkout absent")
def test_agent_event_enum_and_required_fields_match_pilot_schema(tmp_path):
    schema = json.loads(PILOT_EVENT_SCHEMA.read_text(encoding="utf-8"))
    assert schema["properties"]["event_version"]["const"] == EVENT_VERSION
    assert set(schema["properties"]["event_type"]["enum"]) == set(EVENT_TYPES)
    assert set(schema["required"]) == {
        "event_version",
        "event_id",
        "event_type",
        "occurred_at",
        "source",
        "tenant_id",
        "correlation",
    }

    store = _store(tmp_path)
    row = store.append_event(
        _event(event_id="parity-1", occurred_at="2026-12-27T08:00:00+08:00")
    )
    event = row["event"]
    for key in schema["required"]:
        assert key in event
    assert event["event_type"] in schema["properties"]["event_type"]["enum"]
    assert event["event_version"] == schema["properties"]["event_version"]["const"]
