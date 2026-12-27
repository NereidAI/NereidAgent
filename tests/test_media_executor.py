# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Media/maintenance capability executors, Artifact v1 production and fail-closed."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from mission_support import make_mission, make_step, migrated_store

from nereid_agent.confirm import Manager
from nereid_agent.media import (
    DeterministicLocalMediaProducer,
    MediaCapabilityError,
    MediaExecutor,
    MediaProduced,
    MediaProducerRegistry,
)
from nereid_agent.missions import states
from nereid_agent.missions.service import MissionService
from nereid_agent.outbox import ArtifactStore, LocalSpoolUploader


class FakeLinkUploader:
    def __init__(self, fail_times: int = 0):
        self.fail_times = fail_times
        self.calls: list[str] = []

    def upload(self, manifest, file_obj):  # noqa: ANN001
        self.calls.append(manifest["artifact_id"])
        data = file_obj.read()
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("temporary link outage")
        return {
            "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
            "storage_provider": "fake-link",
            "storage_key": f"tenants/{manifest['tenant_id']}/artifacts/{manifest['artifact_id']}",
        }


def _media_env(tmp_path, *, producers: MediaProducerRegistry | None = None):
    store = migrated_store(tmp_path)
    spool = tmp_path / "spool"
    manager = Manager(str(tmp_path / "audit.jsonl"))
    artifact_store = ArtifactStore(
        store.conn,
        spool,
        lock=store.lock,
        outbox=store.outbox,
        auditor=manager,
    )
    registry = producers
    if registry is None:
        registry = MediaProducerRegistry()
        registry.register("dog-1", DeterministicLocalMediaProducer())
    executor = MediaExecutor(artifact_store, registry)
    return store, artifact_store, executor, manager, spool


def test_media_executor_produces_artifacts_and_links_mission_step_correlation(tmp_path):
    store, artifact_store, executor, manager, spool = _media_env(tmp_path)
    service = MissionService(store, media_executor=executor)
    mission = make_mission(
        steps=[
            make_step(
                "shot",
                "media.capture_still",
                risk="media",
                params={"format": "png", "artifact_alias": "arrival-still"},
            ),
            make_step(
                "clip",
                "media.record_clip",
                risk="media",
                params={"duration_s": 2.5, "sensor_id": "cam-1", "include_audio": True},
            ),
            make_step(
                "logs",
                "artifact.collect_logs",
                risk="maintenance",
                params={"types": ["agent", "system"], "since": "2026-12-26T10:00:00+08:00"},
            ),
        ]
    )
    snapshot = service.intake(mission)
    assert snapshot["state"] == states.COMPLETED
    assert [s["state"] for s in snapshot["steps"]] == [
        states.STEP_SUCCEEDED,
        states.STEP_SUCCEEDED,
        states.STEP_SUCCEEDED,
    ]

    rows = store.conn.execute(
        "SELECT * FROM artifacts ORDER BY created_at, artifact_id"
    ).fetchall()
    assert len(rows) == 4  # one still, one clip, two collected log artifacts
    by_step: dict[str, list[dict]] = {}
    for row in rows:
        manifest = artifact_store.get_manifest(row["artifact_id"])
        by_step.setdefault(manifest["step_id"], []).append(manifest)
        assert manifest["artifact_version"] == "nereid.artifact/v1"
        assert manifest["tenant_id"] == "tenant-test"
        assert manifest["device_id"] == "dog-1"
        assert manifest["edge_id"]
        assert manifest["mission_id"] == "mission-test-001"
        assert manifest["job_id"] == "job-test-001"
        assert manifest["correlation"]["session_id"] == "sess-test-1"
        assert manifest["correlation"]["run_id"] == "run-test-1"
        assert manifest["correlation"]["job_id"] == "job-test-001"
        assert manifest["correlation"]["mission_id"] == "mission-test-001"
        assert manifest["correlation"]["step_id"] == manifest["step_id"]
        with artifact_store.open_bytes(row["artifact_id"]) as handle:
            data = handle.read()
        assert hashlib.sha256(data).hexdigest() == manifest["sha256"]
        assert len(data) == manifest["size_bytes"]
        # Real spool bytes exist and are hash-addressed.
        assert (spool / row["artifact_id"] / f"{manifest['sha256']}.bin").is_file()

    assert len(by_step["shot"]) == 1
    shot = by_step["shot"][0]
    assert shot["kind"] == "image"
    assert shot["content_type"] == "image/png"
    assert shot["artifact_id"].startswith("arrival-still-")
    with artifact_store.open_bytes(shot["artifact_id"]) as handle:
        assert handle.read().startswith(b"\x89PNG\r\n\x1a\n")

    clip = by_step["clip"][0]
    assert clip["kind"] == "video"
    assert clip["content_type"] == "video/x-nereidagent-synthetic"

    assert len(by_step["logs"]) == 2
    assert {m["kind"] for m in by_step["logs"]} == {"log"}
    assert {m["content_type"] for m in by_step["logs"]} == {"text/plain; charset=utf-8"}

    # Step results/report synthetic provenance; step_succeeded events carry refs.
    capture_step = next(s for s in snapshot["steps"] if s["step_id"] == "shot")
    assert capture_step["state"] == states.STEP_SUCCEEDED
    attempts = store.list_attempts("mission-test-001", "shot")
    assert attempts[0]["result"]["artifact_id"] == shot["artifact_id"]
    assert attempts[0]["result"]["producer"] == "deterministic-local"
    assert attempts[0]["result"]["synthetic"] is True
    events = store.outbox.list_for_aggregate("mission:mission-test-001")
    shot_event = next(
        e for e in events
        if e["event"]["event_type"] == "mission.step.succeeded"
        and e["event"].get("step_id") == "shot"
    )
    assert shot_event["event"]["artifact_refs"][0]["artifact_id"] == shot["artifact_id"]
    assert shot_event["event"]["artifact_refs"][0]["sha256"] == shot["sha256"]
    assert "PNG" not in json.dumps(shot_event["event"])

    # Audit record carries correlation/grant/catalog and metadata-only refs.
    audit_records = [
        json.loads(line)
        for line in (tmp_path / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    stored = next(
        r for r in audit_records
        if r.get("capability") == "media.capture_still"
        and r.get("result") == "media_artifact_stored"
    )
    assert stored["mission_id"] == "mission-test-001"
    assert stored["step_id"] == "shot"
    assert stored["job_id"] == "job-test-001"
    assert stored["session_id"] == "sess-test-1"
    assert stored["plan_id"] == "plan-test-1"
    assert stored["grant_id"] == "grant-test-001"
    assert stored["catalog_version"] == "media-capabilities/v1@1.0.0"
    assert stored["artifact_refs"][0]["sha256"] == shot["sha256"]
    assert "PNG" not in json.dumps(stored)

    # Upload completion emits contract artifact.available events, not upload-time
    # spooling; each event remains metadata/hash only.
    before = store.outbox.list_for_aggregate("mission:mission-test-001")
    assert not any(e["event"]["event_type"] == "artifact.available" for e in before)
    result = artifact_store.dispatch_pending_artifacts(FakeLinkUploader())
    assert result["succeeded_count"] == 4
    after = store.outbox.list_for_aggregate("mission:mission-test-001")
    available = [
        e["event"] for e in after if e["event"]["event_type"] == "artifact.available"
    ]
    assert len(available) == 4
    for event in available:
        assert event["correlation"]["mission_id"] == "mission-test-001"
        assert event["artifact_refs"][0]["storage_status"] == "available"
        assert "sha256" in event["artifact_refs"][0]
        assert len(json.dumps(event).encode("utf-8")) < 4096


def test_media_executor_is_idempotent_for_same_mission_step_retry(tmp_path):
    store, artifact_store, executor, _, _ = _media_env(tmp_path)
    step = make_step(
        "shot",
        "media.capture_still",
        risk="media",
        params={"format": "jpeg"},
    )
    context = {
        "tenant_id": "tenant-test",
        "device_id": "dog-1",
        "edge_id": "edge-1",
        "mission_id": "mission-test-001",
        "job_id": "job-test-001",
        "step_id": "shot",
        "session_id": "sess-1",
    }
    first = executor.execute(step, context)
    second = executor.execute(step, context)
    assert first["artifact_id"] == second["artifact_id"]
    assert first["sha256"] == second["sha256"]
    count = store.conn.execute("SELECT COUNT(*) AS c FROM artifacts").fetchone()["c"]
    assert count == 1


def test_media_executor_fails_closed_without_registered_producer_or_capability(tmp_path):
    store, artifact_store, executor, _, spool = _media_env(
        tmp_path, producers=MediaProducerRegistry()
    )
    service = MissionService(store, media_executor=executor)
    mission = make_mission(
        steps=[
            make_step(
                "shot",
                "media.capture_still",
                risk="media",
                params={"format": "png"},
                on_failure="abort",
            )
        ]
    )
    snapshot = service.intake(mission)
    assert snapshot["state"] == states.FAILED
    attempts = store.list_attempts("mission-test-001", "shot")
    assert attempts[0]["error_code"] == "media_adapter_unavailable"
    assert store.conn.execute("SELECT COUNT(*) AS c FROM artifacts").fetchone()["c"] == 0
    assert not any(spool.rglob("*")) or not any(p.is_file() for p in spool.rglob("*"))

    class CaptureOnlyProducer:
        name = "capture-only"
        synthetic = True

        def supports(self, capability: str) -> bool:
            return capability == "media.capture_still"

        def produce(self, capability, params, context):  # noqa: ANN001
            return MediaProduced(b"png", "image", "image/png")

    registry = MediaProducerRegistry()
    registry.register("dog-1", CaptureOnlyProducer())
    executor2 = MediaExecutor(artifact_store, registry)
    with pytest.raises(MediaCapabilityError) as ei:
        executor2.execute(
            make_step("clip", "media.record_clip", risk="media", params={"duration_s": 1}),
            {
                "tenant_id": "tenant-test",
                "device_id": "dog-1",
                "mission_id": "m1",
                "step_id": "clip",
            },
        )
    assert ei.value.code == "media_adapter_unavailable"

    with pytest.raises(MediaCapabilityError) as ei:
        executor2.execute(
            make_step(
                "shot",
                "media.capture_still",
                risk="media",
                params={"format": "png", "artifact_alias": "../escape"},
            ),
            {
                "tenant_id": "tenant-test",
                "device_id": "dog-1",
                "mission_id": "m1",
                "step_id": "shot",
            },
        )
    assert ei.value.code == "invalid_artifact_alias"
    assert not (tmp_path / "escape").exists()


def test_media_producer_requires_explicit_adapter_registration(tmp_path):
    registry = MediaProducerRegistry()
    with pytest.raises(MediaCapabilityError):
        registry.register("dog-1", DeterministicLocalMediaProducer())
        registry.register("dog-1", DeterministicLocalMediaProducer())
