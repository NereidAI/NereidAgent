# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Local Artifact v1 spool, manifest, idempotency, retry and chunk state."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from nereid_agent.missions.migrate import connect, migrate_up
from nereid_agent.outbox import (
    ArtifactConflict,
    ArtifactRetentionPolicy,
    ArtifactStore,
    ArtifactUploadError,
    LocalSpoolUploader,
)

PILOT_ARTIFACT_SCHEMA = (
    Path(__file__).resolve().parents[2]
    / "NereidPilot"
    / "contracts"
    / "capabilities"
    / "artifact-v1.schema.json"
)


def _store(tmp_path, clock=None, name: str = "artifacts.db"):
    db = tmp_path / name
    migrate_up(db)
    conn = connect(db)
    return ArtifactStore(conn, tmp_path / "spool", clock=clock), db


def _kwargs(**overrides):
    kwargs = dict(
        tenant_id="tenant-test",
        device_id="dog-1",
        edge_id="edge-1",
        kind="image",
        content_type="image/png",
        correlation={"mission_id": "m1", "step_id": "shot"},
        mission_id="m1",
        job_id="job-1",
        step_id="shot",
    )
    kwargs.update(overrides)
    return kwargs


class FakeUploader:
    def __init__(self, *, fail_times: int = 0, bad_receipt_hashes: int = 0):
        self.fail_times = fail_times
        self.bad_receipt_hashes = bad_receipt_hashes
        self.calls: list[str] = []
        self.objects: dict[str, bytes] = {}

    def upload(self, manifest, file_obj):  # noqa: ANN001
        artifact_id = manifest["artifact_id"]
        data = file_obj.read()
        self.calls.append(artifact_id)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("link chunk endpoint unavailable")
        if self.bad_receipt_hashes > 0:
            self.bad_receipt_hashes -= 1
            return {"sha256": "0" * 64, "size_bytes": len(data)}
        # A fake idempotent object store keyed by artifact_id. Retries overwrite
        # the same key rather than creating a second remote object.
        self.objects[artifact_id] = data
        return {
            "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
            "storage_provider": "fake-link",
            "storage_key": f"tenants/tenant-test/artifacts/{artifact_id}",
            "upload_id": f"upload-{artifact_id}",
            "chunk_size": 4096,
            "received_chunks": [0],
        }


def test_bytes_are_hashed_fsynced_atomically_and_manifest_is_exact(tmp_path):
    store, db = _store(tmp_path)
    payload = b"hello-artifact-bytes"
    expected_hash = hashlib.sha256(payload).hexdigest()
    manifest = store.store_bytes(payload, artifact_id="art-1", **_kwargs())

    assert manifest == {
        "artifact_version": "nereid.artifact/v1",
        "artifact_id": "art-1",
        "tenant_id": "tenant-test",
        "device_id": "dog-1",
        "edge_id": "edge-1",
        "correlation": {"mission_id": "m1", "step_id": "shot"},
        "mission_id": "m1",
        "job_id": "job-1",
        "step_id": "shot",
        "kind": "image",
        "content_type": "image/png",
        "size_bytes": len(payload),
        "sha256": expected_hash,
        "created_at": manifest["created_at"],
        "retention_class": "standard",
        "storage": {
            "provider": "local-spool",
            "key": f"art-1/{expected_hash}.bin",
            "status": "pending",
        },
        "upload": {"upload_id": "", "chunk_size": 0, "received_chunks": []},
    }
    with store.open_bytes("art-1") as handle:
        assert handle.read() == payload
    assert (tmp_path / "spool" / "art-1" / f"{expected_hash}.bin").is_file()
    # Spooling is not upload: artifact.available waits for a verified uploader
    # receipt and no event is emitted at local persistence time.
    assert store.outbox.list_for_aggregate("mission:m1") == []

    # Structured metadata survives reopening.
    reopened = ArtifactStore(connect(db), tmp_path / "spool")
    assert reopened.get_manifest("art-1")["sha256"] == expected_hash


def test_artifact_store_emits_redacted_audit_metadata(tmp_path):
    class FakeAuditor:
        def __init__(self):
            self.records = []

        def audit_event(self, **kwargs):
            self.records.append(kwargs)

    store, _ = _store(tmp_path)
    auditor = FakeAuditor()
    store.auditor = auditor
    manifest = store.store_bytes(b"audited", artifact_id="art-audit", **_kwargs(kind="log"))

    assert len(auditor.records) == 1
    record = auditor.records[0]
    assert record["risk"] == "maintenance"
    assert record["capability"] == "artifact.log"
    ref = record["artifact_refs"][0]
    assert ref["artifact_id"] == "art-audit"
    assert ref["sha256"] == manifest["sha256"]
    assert ref["size_bytes"] == manifest["size_bytes"]
    assert "audited" not in str(record)


def test_same_id_and_hash_is_idempotent_but_different_bytes_conflicts(tmp_path):
    store, _ = _store(tmp_path)
    first = store.store_bytes(b"same", artifact_id="art-idem", idempotency_key="key-1", **_kwargs())
    second = store.store_bytes(b"same", artifact_id="art-idem", idempotency_key="key-1", **_kwargs())
    assert second == first
    assert len(store.outbox.list_for_aggregate("mission:m1")) == 0

    with pytest.raises(ArtifactConflict, match="different content"):
        store.store_bytes(b"different", artifact_id="art-idem", **_kwargs())

    # The idempotency key is the retry identity even if the caller regenerates
    # the local artifact_id; matching bytes converge on the original manifest.
    converged = store.store_bytes(
        b"same", artifact_id="art-other-generated", idempotency_key="key-1", **_kwargs()
    )
    assert converged["artifact_id"] == "art-idem"
    with pytest.raises(ArtifactConflict, match="idempotency_key"):
        store.store_bytes(
            b"different-key-bytes",
            artifact_id="art-other-content",
            idempotency_key="key-1",
            **_kwargs(),
        )


def test_artifact_id_path_traversal_rejected(tmp_path):
    store, _ = _store(tmp_path)
    with pytest.raises(ArtifactConflict, match="safe"):
        store.store_bytes(b"x", artifact_id="../evil", **_kwargs())
    assert not (tmp_path / "evil").exists()
    assert not (tmp_path / "spool" / "evil").exists()


def test_successful_dispatch_marks_available_and_verifies_receipt(tmp_path):
    store, _ = _store(tmp_path)
    store.store_bytes(b"png-bytes", artifact_id="art-up", **_kwargs())
    uploader = FakeUploader()

    result = store.dispatch_pending_artifacts(uploader)
    assert result == {
        "claimed": 1,
        "succeeded": ["art-up"],
        "failed": [],
        "succeeded_count": 1,
        "failed_count": 0,
    }
    assert uploader.calls == ["art-up"]
    manifest = store.get_manifest("art-up")
    assert manifest["storage"]["status"] == "available"
    assert manifest["storage"]["provider"] == "fake-link"
    assert manifest["upload"]["upload_id"] == "upload-art-up"
    assert manifest["upload"]["received_chunks"] == [0]
    row = store.get_row("art-up")
    assert row["acked_at"]
    assert row["attempts"] == 1


def test_failure_retry_reopen_and_idempotent_remote_object(tmp_path):
    current = [datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc)]
    store, db = _store(tmp_path, clock=lambda: current[0])
    store.store_bytes(b"retry-bytes", artifact_id="art-retry", **_kwargs())
    uploader = FakeUploader(fail_times=1)

    first = store.dispatch_pending_artifacts(uploader)
    assert first["failed_count"] == 1
    row = store.get_row("art-retry")
    assert row["storage_status"] == "failed"
    assert row["attempts"] == 1
    assert row["last_error"] == "link chunk endpoint unavailable"
    assert row["next_retry_at"] > current[0].isoformat()

    failed_events = [
        e["event"]["event_type"]
        for e in store.outbox.list_for_aggregate("mission:m1")
    ]
    assert failed_events == ["artifact.upload_failed"]

    # Backoff time advances; a new process/connection reopens spool and DB.
    current[0] += timedelta(seconds=2)
    reopened = ArtifactStore(connect(db), tmp_path / "spool", clock=lambda: current[0])
    assert [m["artifact_id"] for m in reopened.list_pending()] == ["art-retry"]

    second = reopened.dispatch_pending_artifacts(uploader)
    assert second["succeeded"] == ["art-retry"]
    assert uploader.calls == ["art-retry", "art-retry"]
    assert list(uploader.objects) == ["art-retry"]
    assert uploader.objects["art-retry"] == b"retry-bytes"
    assert reopened.get_manifest("art-retry")["storage"]["status"] == "available"
    events = [
        e["event"]["event_type"]
        for e in reopened.outbox.list_for_aggregate("mission:m1")
    ]
    assert events == ["artifact.upload_failed", "artifact.available"]


def test_hash_mismatch_receipt_fails_then_correct_replay_succeeds(tmp_path):
    current = [datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc)]
    store, db = _store(tmp_path, clock=lambda: current[0])
    store.store_bytes(b"hash-check", artifact_id="art-hash", **_kwargs())

    bad = FakeUploader(bad_receipt_hashes=1)
    result = store.dispatch_pending_artifacts(bad)
    assert result["failed_count"] == 1
    assert "sha256" in store.get_row("art-hash")["last_error"]

    current[0] += timedelta(seconds=2)
    reopened = ArtifactStore(connect(db), tmp_path / "spool", clock=lambda: current[0])
    good = FakeUploader()
    result = reopened.dispatch_pending_artifacts(good)
    assert result["succeeded"] == ["art-hash"]


def test_chunk_metadata_validation_and_resume_state(tmp_path):
    store, db = _store(tmp_path)
    store.store_bytes(b"chunks", artifact_id="art-chunks", **_kwargs())
    store.begin_upload("art-chunks", "upload-1", 1024)
    store.mark_chunk_received("art-chunks", 0)
    store.mark_chunk_received("art-chunks", 2)

    with pytest.raises(ArtifactConflict, match="already recorded"):
        store.mark_chunk_received("art-chunks", 0)
    with pytest.raises(ArtifactConflict, match="outside"):
        store.mark_chunk_received("art-chunks", 3, total_chunks=3)
    with pytest.raises(ArtifactConflict, match="non-negative"):
        store.mark_chunk_received("art-chunks", -1)

    reopened = ArtifactStore(connect(db), tmp_path / "spool")
    manifest = reopened.get_manifest("art-chunks")
    assert manifest["upload"] == {
        "upload_id": "upload-1",
        "chunk_size": 1024,
        "received_chunks": [0, 2],
    }


def test_begin_upload_sets_reclaimable_lease_but_unexpired_lease_is_exclusive(tmp_path):
    store, db = _store(tmp_path)
    store.store_bytes(b"chunk-lease", artifact_id="art-chunk-lease", **_kwargs())
    manifest = store.begin_upload("art-chunk-lease", "upload-1", 1024)
    assert manifest["upload"]["upload_id"] == "upload-1"

    row = store.get_row("art-chunk-lease")
    assert row["storage_status"] == "uploading"
    assert row["leased_at"]

    # Another dispatcher with the normal 300s lease must not steal the active
    # chunk session.
    active_result = store.dispatch_pending_artifacts(FakeUploader())
    assert active_result["claimed"] == 0
    assert active_result["succeeded"] == []
    assert store.get_row("art-chunk-lease")["storage_status"] == "uploading"

    # After reopening with an expired/zero lease, recovery claims and completes.
    reopened = ArtifactStore(connect(db), tmp_path / "spool", lease_duration_s=0)
    result = reopened.dispatch_pending_artifacts(LocalSpoolUploader())
    assert result["succeeded"] == ["art-chunk-lease"]
    final = reopened.get_manifest("art-chunk-lease")
    assert final["storage"]["status"] == "available"
    assert final["upload"]["upload_id"] == "upload-1"
    assert final["upload"]["chunk_size"] == 1024


def test_stale_uploading_claim_is_reclaimed_after_restart(tmp_path):
    store, db = _store(tmp_path)
    store.store_bytes(b"crashed-upload", artifact_id="art-stale", **_kwargs())
    # Simulate a process crash after the claim but before success/failure.
    with store.lock:
        store.conn.execute(
            "UPDATE artifacts SET storage_status='uploading', leased_at=? "
            "WHERE artifact_id=?",
            ("2000-01-01T00:00:00+00:00", "art-stale"),
        )
        store.conn.commit()

    reopened = ArtifactStore(connect(db), tmp_path / "spool", lease_duration_s=0)
    result = reopened.dispatch_pending_artifacts(FakeUploader())
    assert result["succeeded"] == ["art-stale"]
    assert reopened.get_manifest("art-stale")["storage"]["status"] == "available"


def test_pending_artifact_survives_restart_and_dispatches(tmp_path):
    store, db = _store(tmp_path)
    store.store_bytes(b"restart", artifact_id="art-restart", **_kwargs())
    reopened = ArtifactStore(connect(db), tmp_path / "spool")
    assert len(reopened.list_pending()) == 1
    result = reopened.dispatch_pending_artifacts(FakeUploader())
    assert result["succeeded"] == ["art-restart"]


def test_retention_cleaner_never_deletes_unuploaded_and_respects_policy(tmp_path):
    current = [datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc)]
    store, db = _store(tmp_path, clock=lambda: current[0])

    store.store_bytes(
        b"failed-keep", artifact_id="art-failed", **_kwargs(mission_id="m-failed", correlation={"mission_id": "m-failed"})
    )
    store.store_bytes(
        b"remote-std", artifact_id="art-remote-std", **_kwargs(mission_id="m-std", correlation={"mission_id": "m-std"}, retention_class="standard")
    )
    store.store_bytes(
        b"remote-eph", artifact_id="art-remote-eph", **_kwargs(mission_id="m-eph", correlation={"mission_id": "m-eph"}, retention_class="ephemeral")
    )

    class SelectiveUploader(FakeUploader):
        def upload(self, manifest, file_obj):  # noqa: ANN001
            if manifest["artifact_id"] == "art-failed":
                raise RuntimeError("still failing")
            return super().upload(manifest, file_obj)

    first_dispatch = store.dispatch_pending_artifacts(SelectiveUploader())
    assert first_dispatch["succeeded_count"] == 2
    assert first_dispatch["failed"][0]["artifact_id"] == "art-failed"

    store.store_bytes(
        b"local-keep", artifact_id="art-local", **_kwargs(mission_id="m-local", correlation={"mission_id": "m-local"})
    )
    # Failed art-failed is still backing off, so the local receipt claims only
    # the freshly spooled artifact-local row.
    local_dispatch = store.dispatch_pending_artifacts(LocalSpoolUploader())
    assert local_dispatch["succeeded"] == ["art-local"]
    with store.lock:
        store.conn.execute(
            "UPDATE artifacts SET storage_provider='local-spool' WHERE artifact_id='art-local'"
        )
        store.conn.commit()

    store.store_bytes(
        b"uploading-keep", artifact_id="art-uploading", **_kwargs(mission_id="m-up", correlation={"mission_id": "m-up"})
    )
    store.begin_upload("art-uploading", "upload-active", 1024)
    store.store_bytes(
        b"pending-keep", artifact_id="art-pending", **_kwargs(mission_id="m-pending", correlation={"mission_id": "m-pending"})
    )
    store.store_bytes(
        b"pending-late", artifact_id="art-pending-2", **_kwargs(mission_id="m-pending2", correlation={"mission_id": "m-pending2"})
    )

    policy = ArtifactRetentionPolicy(
        standard_seconds=7 * 86400,
        evidence_seconds=90 * 86400,
        ephemeral_seconds=86400,
        cleanup_local_spool_provider=False,
    )
    current[0] += timedelta(days=2)
    cleanup = store.cleanup_uploaded_spool(policy)
    assert "art-remote-eph" in cleanup["removed"]
    assert "art-remote-std" not in cleanup["removed"]
    assert not (tmp_path / "spool" / "art-remote-eph").exists()
    assert (tmp_path / "spool" / "art-remote-std").exists()
    for kept in ("art-pending", "art-pending-2", "art-failed", "art-uploading", "art-local"):
        assert kept not in cleanup["removed"]
        assert any((tmp_path / "spool" / kept).glob("*.bin"))

    # Far future still never deletes unuploaded artifacts or local-spool
    # authoritative bytes under the default policy.
    current[0] += timedelta(days=365)
    cleanup2 = store.apply_retention_policy(policy)
    assert "art-remote-std" in cleanup2["removed"]
    for kept in ("art-pending", "art-pending-2", "art-failed", "art-uploading", "art-local"):
        assert kept not in cleanup2["removed"]
        assert any((tmp_path / "spool" / kept).glob("*.bin"))
    # Rows/manifests survive as audit metadata after byte cleanup.
    assert store.get_manifest("art-remote-std")["storage"]["status"] == "available"
    assert store.get_row("art-remote-eph") is not None

    # Explicit operator opt-in can clean local-spool provider copies too.
    permissive = ArtifactRetentionPolicy(
        standard_seconds=0,
        evidence_seconds=0,
        ephemeral_seconds=0,
        cleanup_local_spool_provider=True,
    )
    cleanup_local = store.cleanup_uploaded_spool(permissive)
    assert "art-local" in cleanup_local["removed"]
    assert not (tmp_path / "spool" / "art-local").exists()
    # Unuploaded rows remain protected even with permissive local cleanup.
    for kept in ("art-pending", "art-pending-2", "art-failed", "art-uploading"):
        assert kept not in cleanup_local["removed"]
        assert any((tmp_path / "spool" / kept).glob("*.bin"))


def test_upload_receipt_requires_hash_size_and_never_persists_signed_url_or_secrets(tmp_path):
    current = [datetime(2026, 12, 27, 0, 0, tzinfo=timezone.utc)]
    store, db = _store(tmp_path, clock=lambda: current[0])
    store.store_bytes(b"secret-check-bytes", artifact_id="art-secret", **_kwargs())

    class UnsignedReceiptUploader:
        def upload(self, manifest, file_obj):  # noqa: ANN001
            data = file_obj.read()
            return {
                "sha256": hashlib.sha256(data).hexdigest(),
                "size_bytes": len(data),
                "storage_provider": "fake-link",
                "storage_key": "tenants/t/artifacts/art-secret",
                "signed_url": "https://link.example/blob/art-secret?token=topsecret",
                "upload_id": "u-1",
            }

    class SignedKeyUploader:
        def upload(self, manifest, file_obj):  # noqa: ANN001
            data = file_obj.read()
            return {
                "sha256": hashlib.sha256(data).hexdigest(),
                "size_bytes": len(data),
                "storage_provider": "fake-link",
                "storage_key": "https://link.example/blob?token=topsecret",
            }

    class FailingSecretUploader:
        def upload(self, manifest, file_obj):  # noqa: ANN001
            raise RuntimeError(
                "upload failed POST https://link.example/blob?token=topsecret&sig=abc "
                "Authorization: Bearer topsecretbearer"
            )

    first = store.dispatch_pending_artifacts(SignedKeyUploader())
    assert first["failed_count"] == 1
    row = store.get_row("art-secret")
    assert row["storage_status"] == "failed"
    assert "topsecret" not in row["last_error"]
    assert (tmp_path / "spool" / "art-secret").exists()

    current[0] += timedelta(seconds=2)
    second = store.dispatch_pending_artifacts(FailingSecretUploader())
    assert second["failed_count"] == 1
    row = store.get_row("art-secret")
    assert "topsecret" not in row["last_error"]
    assert "topsecretbearer" not in row["last_error"]
    assert "?token=" not in row["last_error"]
    event_json = json.dumps(
        [e["event"] for e in store.outbox.list_for_aggregate("mission:m1")]
    )
    assert "topsecret" not in event_json
    assert "signed_url" not in event_json
    assert (tmp_path / "spool" / "art-secret").exists()

    current[0] += timedelta(seconds=2)
    third = store.dispatch_pending_artifacts(UnsignedReceiptUploader())
    assert third["succeeded"] == ["art-secret"]
    manifest = store.get_manifest("art-secret")
    assert manifest["storage"]["status"] == "available"
    manifest_json = json.dumps(manifest)
    assert "signed_url" not in manifest_json
    assert "topsecret" not in manifest_json
    events = store.outbox.list_for_aggregate("mission:m1")
    available = [e["event"] for e in events if e["event"]["event_type"] == "artifact.available"]
    assert len(available) == 1
    assert "topsecret" not in json.dumps(available[0])
    assert "signed_url" not in json.dumps(available[0])
    assert "secret-check-bytes" not in json.dumps(available[0])

    # A receipt without verifiable sha256/size does not count as completion.
    store.store_bytes(b"unverified", artifact_id="art-unverified", **_kwargs())

    class NoHashUploader:
        def upload(self, manifest, file_obj):  # noqa: ANN001
            return None

    current[0] += timedelta(seconds=5)
    result = store.dispatch_pending_artifacts(NoHashUploader())
    assert result["failed"] and result["failed"][0]["artifact_id"] == "art-unverified"
    assert store.get_row("art-unverified")["storage_status"] == "failed"
    assert (tmp_path / "spool" / "art-unverified").exists()


@pytest.mark.skipif(not PILOT_ARTIFACT_SCHEMA.exists(), reason="Pilot sibling checkout absent")
def test_artifact_manifest_matches_pilot_schema_required_fields(tmp_path):
    schema = json.loads(PILOT_ARTIFACT_SCHEMA.read_text(encoding="utf-8"))
    store, _ = _store(tmp_path)
    manifest = store.store_bytes(b"schema", artifact_id="art-schema", **_kwargs())
    for key in schema["required"]:
        assert key in manifest
    assert manifest["artifact_version"] == schema["properties"]["artifact_version"]["const"]
    assert manifest["kind"] in schema["properties"]["kind"]["enum"]
    assert manifest["retention_class"] in schema["properties"]["retention_class"]["enum"]
    assert manifest["storage"]["status"] in schema["properties"]["storage"]["properties"]["status"]["enum"]
