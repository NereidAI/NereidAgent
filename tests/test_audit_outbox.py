# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Audit-v2 JSONL compatibility plus transactional audit/event outbox."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from nereid_agent.confirm import Manager
from nereid_agent.outbox import EventOutboxStore, OutboxError
from nereid_agent.missions.migrate import connect, migrate_up

PILOT_AUDIT_SCHEMA = (
    Path(__file__).resolve().parents[2]
    / "NereidPilot"
    / "contracts"
    / "capabilities"
    / "audit-event-v2.schema.json"
)


def _outbox(tmp_path):
    db = tmp_path / "audit.db"
    migrate_up(db)
    return EventOutboxStore(connect(db), db_path=str(db)), db


def _audit_kwargs(**overrides):
    kwargs = dict(
        tenant_id="tenant-test",
        session_id="sess-1",
        run_id="run-1",
        work_request_id="wr-1",
        work_set_id="ws-1",
        job_id="job-1",
        mission_id="mission-1",
        plan_id="plan-1",
        step_id="s1",
        device_id="dog-1",
        token_present=True,
        result="allowed",
        tool="invoke_device",
        capability="navigation.goal",
        canonical_hash="a" * 64,
        risk="write",
        catalog_version="robot-capabilities/v1@1.0.0",
        mission_version="mission/v1",
        decision_id="decision-1",
        decision_version=3,
        grant_id="grant-1",
        error_code=None,
        wire_reference={
            "adapter": "edgex",
            "function": "invoke_device",
            "method": "POST",
            "rendered_sha256": "b" * 64,
            "redacted": True,
        },
        artifact_refs=[],
    )
    kwargs.update(overrides)
    return kwargs


def test_audit_jsonl_and_audit_event_outbox_dual_write_complete_record(tmp_path):
    outbox, db = _outbox(tmp_path)
    audit_path = tmp_path / "audit.jsonl"
    manager = Manager(str(audit_path), audit_sink=outbox.insert_audit_record)

    manager.audit_event(**_audit_kwargs())

    lines = audit_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    jsonl_record = json.loads(lines[0])

    audit_rows = outbox.list_audit()
    assert len(audit_rows) == 1
    row = audit_rows[0]
    assert row["audit_seq"] == 1
    assert row["event_id"] == "audit-000001"
    assert len(row["record_hash"]) == 64
    db_record = row["audit"]
    assert db_record == jsonl_record
    for key, value in _audit_kwargs().items():
        assert db_record[key] == value

    events = outbox.list_for_aggregate("mission:mission-1")
    assert len(events) == 1
    event = events[0]["event"]
    assert event["event_type"] == "audit.record"
    assert event["event_id"] == "audit-000001"
    assert event["mission_id"] == "mission-1"
    assert event["correlation"]["grant_id"] == "grant-1"
    assert event["canonical_hash"] == "a" * 64

    # Reopening the DB preserves the audit outbox and replay state. Acking the
    # audit.record event must synchronize audit_outbox's own replay status.
    reopened = EventOutboxStore(connect(db), db_path=str(db))
    assert len(reopened.list_audit()) == 1
    assert reopened.replay_pending(_NoopTransport())["acked_count"] == 1
    audit_row = reopened.list_audit()[0]
    assert audit_row["status"] == "acked"
    assert audit_row["acked_at"]
    assert audit_row["leased_at"] is None
    assert audit_row["last_error"] == ""


class _NoopTransport:
    def send(self, event):  # noqa: ANN001
        return None


class _FlakyTransport:
    def __init__(self, fail_times: int = 1):
        self.fail_times = fail_times
        self.sent: list[str] = []

    def send(self, event):  # noqa: ANN001
        event_id = event["event_id"]
        self.sent.append(event_id)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("audit transport temporarily unavailable")


def test_audit_claim_marks_audit_row_leased_with_attempt(tmp_path):
    outbox, _ = _outbox(tmp_path)
    outbox.insert_audit_record(_complete_audit_record())

    claimed = outbox.claim_pending()
    assert [row["event_id"] for row in claimed] == ["audit-000001"]
    audit_row = outbox.list_audit()[0]
    assert audit_row["status"] == "leased"
    assert audit_row["attempts"] == 1
    assert audit_row["leased_at"]

    outbox.mark_acked("audit-000001")
    audit_row = outbox.list_audit()[0]
    assert audit_row["status"] == "acked"
    assert audit_row["acked_at"]


def test_failed_audit_replay_syncs_failure_and_later_success_acks_both(tmp_path):
    outbox, _ = _outbox(tmp_path)
    outbox.insert_audit_record(_complete_audit_record())
    transport = _FlakyTransport(fail_times=1)

    first = outbox.replay_pending(transport)
    assert first["failed_count"] == 1
    event_row = outbox.get_by_event_id("audit-000001")
    audit_row = outbox.list_audit()[0]
    assert event_row["status"] == "failed"
    assert "temporarily unavailable" in event_row["last_error"]
    assert audit_row["status"] == "failed"
    assert "temporarily unavailable" in audit_row["last_error"]
    assert audit_row["leased_at"] is None
    assert audit_row["available_at"]

    second = outbox.replay_pending(transport)
    assert second["acked"] == ["audit-000001"]
    event_row = outbox.get_by_event_id("audit-000001")
    audit_row = outbox.list_audit()[0]
    assert event_row["status"] == "acked"
    assert audit_row["status"] == "acked"
    assert audit_row["acked_at"]
    assert audit_row["last_error"] == ""
    assert transport.sent == ["audit-000001", "audit-000001"]


def _complete_audit_record() -> dict:
    return {
        "audit_version": 2,
        "timestamp": "2026-12-27T08:00:00+08:00",
        **_audit_kwargs(),
    }


def test_manager_without_sink_keeps_jsonl_only_and_needs_no_db(tmp_path):
    audit_path = tmp_path / "plain-audit.jsonl"
    manager = Manager(str(audit_path))
    manager.audit_event(tenant_id="t", result="ok", token_present=False)
    record = json.loads(audit_path.read_text(encoding="utf-8").strip())
    assert record["audit_version"] == 2
    assert record["token_present"] is False


def test_audit_sink_rejects_secret_fields_without_writing(tmp_path):
    outbox, _ = _outbox(tmp_path)
    audit_path = tmp_path / "secret-audit.jsonl"
    manager = Manager(str(audit_path), audit_sink=outbox.insert_audit_record)
    manager.audit_event(**_audit_kwargs())

    record = json.loads(audit_path.read_text(encoding="utf-8").splitlines()[0])
    record["token"] = "raw-secret-value"
    with pytest.raises(OutboxError, match="forbidden secret"):
        outbox.insert_audit_record(record)
    # The first valid record remains; the rejected secret-bearing write added
    # no second audit/event row.
    assert len(outbox.list_audit()) == 1
    assert len(outbox.list_pending()) == 1


@pytest.mark.skipif(not PILOT_AUDIT_SCHEMA.exists(), reason="Pilot sibling checkout absent")
def test_audit_record_matches_pilot_required_field_set(tmp_path):
    schema = json.loads(PILOT_AUDIT_SCHEMA.read_text(encoding="utf-8"))
    outbox, _ = _outbox(tmp_path)
    manager = Manager("", audit_sink=outbox.insert_audit_record)
    manager.audit_event(**_audit_kwargs())
    record = outbox.list_audit()[0]["audit"]
    for key in schema["required"]:
        assert key in record
    assert record["audit_version"] == schema["properties"]["audit_version"]["const"]
