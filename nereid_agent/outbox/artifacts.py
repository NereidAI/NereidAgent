# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Local Artifact v1 spool, manifest store and resumable upload boundary.

Bytes never enter SQLite or event envelopes. They are streamed to a temp file,
SHA-256 hashed, fsynced and atomically renamed under
``$NEREIDAGENT_ARTIFACT_SPOOL/<artifact_id>/<sha256>.bin``. SQLite stores the
exact ``nereid.artifact/v1`` manifest plus upload/retry state. The actual
northbound chunk/object transport is injected because NereidLink's ingest API
does not exist in this slice.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, BinaryIO, Callable, Mapping, Protocol

from .events import EventOutboxStore

ARTIFACT_VERSION = "nereid.artifact/v1"
ARTIFACT_KINDS = frozenset({"image", "video", "audio", "log", "rosbag", "report", "other"})
RETENTION_CLASSES = frozenset({"standard", "evidence", "ephemeral"})
_ARTIFACT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_COPY_CHUNK = 1024 * 1024
_URL_QUERY_RE = re.compile(r"(https?://[^\s\"'<>?]+)\?[^\s\"'<>]*")
_BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]+")
_SECRET_QUERY_RE = re.compile(
    r"(?i)(?:token|access_token|sig|signature|secret|password|credential|api_key|expires)="
)
_DEFAULT_RETENTION_S = {"standard": 7 * 86400.0, "evidence": 90 * 86400.0, "ephemeral": 1 * 86400.0}


class ArtifactConflict(ValueError):
    """Same artifact/idempotency key was reused with different bytes/identity."""

    code = "artifact_conflict"


class ArtifactUploadError(RuntimeError):
    """Uploader failed or returned a receipt that did not match local hashes."""

    code = "artifact_upload_failed"


class ArtifactUploader(Protocol):
    """Injectable upload boundary; implement with a Link/Edge chunk client later."""

    def upload(self, manifest: dict[str, Any], file_obj: BinaryIO) -> dict[str, Any] | None: ...


def sanitize_error_text(error: BaseException | str) -> str:
    """Redact URL query secrets and bearer tokens from persisted error text."""
    text = str(error)
    text = _URL_QUERY_RE.sub(r"\1", text)
    text = _BEARER_RE.sub(r"\1[redacted]", text)
    return text


def _parse_iso_timestamp(value: str) -> datetime:
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def artifact_ref_from_manifest(
    manifest: dict[str, Any], *, storage_status: str | None = None
) -> dict[str, Any]:
    """Safe metadata reference placed in events/results (never inline bytes)."""
    storage = manifest.get("storage") or {}
    return {
        "artifact_id": manifest["artifact_id"],
        "kind": manifest["kind"],
        "content_type": manifest["content_type"],
        "size_bytes": int(manifest["size_bytes"]),
        "sha256": manifest["sha256"],
        "storage_provider": str(storage.get("provider") or ""),
        "storage_key": str(storage.get("key") or ""),
        "storage_status": str(storage_status or storage.get("status") or "pending"),
    }


@dataclass(frozen=True)
class ArtifactRetentionPolicy:
    """Configurable local-spool retention for uploaded artifacts.

    Unuploaded artifacts (``pending``, ``failed``, ``uploading``) are never
    selected by the cleaner regardless of age. ``local-spool`` is treated as
    the authoritative object store by default, so its bytes are retained
    unless an operator explicitly enables local-provider cleanup.
    """

    standard_seconds: float = _DEFAULT_RETENTION_S["standard"]
    evidence_seconds: float = _DEFAULT_RETENTION_S["evidence"]
    ephemeral_seconds: float = _DEFAULT_RETENTION_S["ephemeral"]
    cleanup_local_spool_provider: bool = False

    def seconds_for(self, retention_class: str) -> float:
        mapping = {
            "standard": self.standard_seconds,
            "evidence": self.evidence_seconds,
            "ephemeral": self.ephemeral_seconds,
        }
        return float(mapping.get(retention_class, self.standard_seconds))

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ArtifactRetentionPolicy":
        source = os.environ if env is None else env

        def days(name: str, default_days: float) -> float:
            raw = source.get(name)
            if raw in (None, ""):
                return default_days * 86400.0
            try:
                return max(0.0, float(raw)) * 86400.0
            except ValueError:
                return default_days * 86400.0

        cleanup_local = str(source.get("NEREIDAGENT_ARTIFACT_CLEANUP_LOCAL_SPOOL", "")).strip().lower() in {
            "1",
            "true",
            "yes",
        }
        return cls(
            standard_seconds=days("NEREIDAGENT_ARTIFACT_RETENTION_DAYS", 7),
            evidence_seconds=days("NEREIDAGENT_ARTIFACT_EVIDENCE_RETENTION_DAYS", 90),
            ephemeral_seconds=days("NEREIDAGENT_ARTIFACT_EPHEMERAL_RETENTION_DAYS", 1),
            cleanup_local_spool_provider=cleanup_local,
        )


class ArtifactSpool:
    """Filesystem operations for content-hashed artifact bytes."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._root_resolved = self.root.resolve()

    @staticmethod
    def validate_artifact_id(artifact_id: str) -> str:
        if not isinstance(artifact_id, str) or not _ARTIFACT_ID_RE.fullmatch(artifact_id):
            raise ArtifactConflict(
                "artifact_id must be 1-128 safe URL/path characters: "
                "letters, digits, '.', '_' or '-', starting alphanumeric"
            )
        if artifact_id in {".", ".."} or ".." in artifact_id:
            raise ArtifactConflict("artifact_id path traversal is forbidden")
        return artifact_id

    def artifact_dir(self, artifact_id: str) -> Path:
        artifact_id = self.validate_artifact_id(artifact_id)
        path = (self.root / artifact_id).resolve()
        if not str(path).startswith(str(self._root_resolved) + os.sep) and path != self._root_resolved:
            raise ArtifactConflict("artifact path escapes the configured spool root")
        path.mkdir(parents=True, exist_ok=True)
        return path

    def write_atomic(self, artifact_id: str, content: bytes | BinaryIO) -> tuple[Path, int, str]:
        directory = self.artifact_dir(artifact_id)
        digest = hashlib.sha256()
        size = 0
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=directory)
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as out:
                if isinstance(content, (bytes, bytearray, memoryview)):
                    view = memoryview(content)
                    for offset in range(0, len(view), _COPY_CHUNK):
                        chunk = bytes(view[offset : offset + _COPY_CHUNK])
                        out.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                else:
                    while True:
                        chunk = content.read(_COPY_CHUNK)
                        if not chunk:
                            break
                        out.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                out.flush()
                os.fsync(out.fileno())
            sha256 = digest.hexdigest()
            final_path = directory / f"{sha256}.bin"
            os.replace(tmp_path, final_path)
            # Persist the directory entry/rename too.
            dir_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
            return final_path, size, sha256
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    def resolve(self, relative_or_absolute: str | Path) -> Path:
        path = Path(relative_or_absolute)
        resolved = path.resolve() if path.is_absolute() else (self.root / path).resolve()
        if not str(resolved).startswith(str(self._root_resolved) + os.sep):
            raise ArtifactConflict("artifact path escapes the configured spool root")
        return resolved

    def open_bytes(self, local_path: str | Path) -> BinaryIO:
        path = self.resolve(local_path)
        if not path.is_file():
            raise FileNotFoundError(f"artifact bytes missing from spool: {path}")
        return path.open("rb")


class LocalSpoolUploader:
    """A no-network uploader receipt for local closed-loop tests/deployments.

    It re-hashes the readable file and returns the same local-spool storage
    reference. Production replaces this with the Link/Edge chunk uploader.
    """

    def upload(self, manifest: dict[str, Any], file_obj: BinaryIO) -> dict[str, Any]:
        digest = hashlib.sha256()
        size = 0
        while True:
            chunk = file_obj.read(_COPY_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
        if digest.hexdigest() != manifest["sha256"] or size != manifest["size_bytes"]:
            raise ArtifactUploadError("local spool receipt hash/size mismatch")
        return {
            "sha256": digest.hexdigest(),
            "size_bytes": size,
            "storage_provider": "local-spool",
            "storage_key": manifest["storage"]["key"],
            "upload_id": manifest["upload"]["upload_id"],
            "chunk_size": manifest["upload"]["chunk_size"],
            "received_chunks": manifest["upload"]["received_chunks"],
        }


class ArtifactStore:
    """Artifact manifest repository plus filesystem spool coordination."""

    def __init__(
        self,
        conn: Any,
        spool_root: Path | str,
        *,
        clock: Callable[[], datetime] | None = None,
        lock: threading.RLock | None = None,
        outbox: EventOutboxStore | None = None,
        auditor: Any = None,
        lease_duration_s: float = 300.0,
        upload_backoff_base_s: float = 1.0,
        upload_backoff_max_s: float = 300.0,
    ) -> None:
        self.conn = conn
        self.spool = ArtifactSpool(spool_root)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.lock = lock or threading.RLock()
        self.outbox = outbox or EventOutboxStore(
            conn, clock=clock, lock=self.lock
        )
        #: Optional audit-v2 writer (production: confirm.Manager). It records
        #: artifact id/hash/kind/size/storage reference, never byte content.
        self.auditor = auditor
        self.lease_duration_s = lease_duration_s
        self.upload_backoff_base_s = upload_backoff_base_s
        self.upload_backoff_max_s = upload_backoff_max_s

    def _ts(self) -> str:
        return self._clock().isoformat()

    @staticmethod
    def _row_to_manifest(row: Any) -> dict[str, Any]:
        return json.loads(row["manifest_json"])

    def get_row(self, artifact_id: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM artifacts WHERE artifact_id=?", (artifact_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_manifest(self, artifact_id: str) -> dict[str, Any]:
        row = self.get_row(artifact_id)
        if row is None:
            raise FileNotFoundError(f"unknown artifact {artifact_id!r}")
        return self._row_to_manifest(row)

    def open_bytes(self, artifact_id: str) -> BinaryIO:
        row = self.get_row(artifact_id)
        if row is None:
            raise FileNotFoundError(f"unknown artifact {artifact_id!r}")
        return self.spool.open_bytes(row["local_path"])

    def store_bytes(
        self,
        content: bytes | BinaryIO,
        *,
        tenant_id: str,
        device_id: str,
        edge_id: str = "edge-local",
        kind: str,
        content_type: str,
        artifact_id: str | None = None,
        idempotency_key: str = "",
        correlation: dict[str, Any] | None = None,
        mission_id: str = "",
        job_id: str = "",
        step_id: str = "",
        retention_class: str = "standard",
        audit_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if kind not in ARTIFACT_KINDS:
            raise ArtifactConflict(f"invalid artifact kind {kind!r}")
        if retention_class not in RETENTION_CLASSES:
            raise ArtifactConflict(f"invalid retention_class {retention_class!r}")
        if not content_type:
            raise ArtifactConflict("content_type is required")
        artifact_id = artifact_id or uuid.uuid4().hex
        ArtifactSpool.validate_artifact_id(artifact_id)

        with self.lock:
            existing_by_key = None
            if idempotency_key:
                row = self.conn.execute(
                    "SELECT * FROM artifacts WHERE idempotency_key=?",
                    (idempotency_key,),
                ).fetchone()
                existing_by_key = dict(row) if row else None
            if existing_by_key is not None:
                # The idempotency key is the retry identity: a regenerated
                # client artifact_id must converge on the original record.
                artifact_id = existing_by_key["artifact_id"]
                ArtifactSpool.validate_artifact_id(artifact_id)
            existing_by_id = self.get_row(artifact_id)

            # Stream to the spool before touching SQLite. For an existing id/key
            # this also verifies whether the supplied bytes match the manifest.
            final_path, size, sha256 = self.spool.write_atomic(artifact_id, content)
            if existing_by_key is not None:
                if existing_by_key["sha256"] != sha256 or existing_by_key["size_bytes"] != size:
                    raise ArtifactConflict(
                        f"idempotency_key {idempotency_key!r} reused with different content"
                    )
                return self._row_to_manifest(existing_by_key)
            if existing_by_id is not None:
                if existing_by_id["sha256"] != sha256 or existing_by_id["size_bytes"] != size:
                    raise ArtifactConflict(
                        f"artifact_id {artifact_id!r} already exists with different content"
                    )
                if idempotency_key and existing_by_id["idempotency_key"] != idempotency_key:
                    raise ArtifactConflict(
                        f"artifact_id {artifact_id!r} has a different idempotency_key"
                    )
                return self._row_to_manifest(existing_by_id)

            now = self._ts()
            storage_key = f"{artifact_id}/{sha256}.bin"
            manifest: dict[str, Any] = {
                "artifact_version": ARTIFACT_VERSION,
                "artifact_id": artifact_id,
                "tenant_id": tenant_id,
                "device_id": device_id,
                "edge_id": edge_id,
                "correlation": dict(correlation or {}),
                "mission_id": mission_id,
                "job_id": job_id,
                "step_id": step_id,
                "kind": kind,
                "content_type": content_type,
                "size_bytes": size,
                "sha256": sha256,
                "created_at": now,
                "retention_class": retention_class,
                "storage": {
                    "provider": "local-spool",
                    "key": storage_key,
                    "status": "pending",
                },
                "upload": {"upload_id": "", "chunk_size": 0, "received_chunks": []},
            }
            # Keep optional ids out when empty to mirror the schema's optional
            # properties while still storing them in dedicated columns.
            for optional in ("mission_id", "job_id", "step_id"):
                if not manifest[optional]:
                    manifest.pop(optional)

            self.conn.execute(
                """
                INSERT INTO artifacts (
                    artifact_id, idempotency_key, tenant_id, device_id, edge_id,
                    mission_id, job_id, step_id, kind, content_type,
                    size_bytes, sha256, manifest_json, local_path,
                    storage_provider, storage_key, storage_status,
                    upload_id, chunk_size, received_chunks_json,
                    attempts, last_error, next_retry_at, leased_at, acked_at,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          'local-spool', ?, 'pending', '', 0, '[]',
                          0, '', ?, NULL, NULL, ?, ?)
                """,
                (
                    artifact_id,
                    idempotency_key or None,
                    tenant_id,
                    device_id,
                    edge_id,
                    mission_id,
                    job_id,
                    step_id,
                    kind,
                    content_type,
                    size,
                    sha256,
                    json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                    str(final_path),
                    storage_key,
                    now,
                    now,
                    now,
                ),
            )
            # Artifact bytes/manifest are durable before upload. The contract
            # ``artifact.available`` event is emitted only after an uploader
            # verifies the SHA-256/size receipt (or ``artifact.upload_failed``
            # on failure), never at local spool time.
            self.conn.commit()

        self._audit_artifact_stored(manifest, audit_context=audit_context)
        return manifest

    def _audit_artifact_stored(
        self, manifest: dict[str, Any], *, audit_context: dict[str, Any] | None = None
    ) -> None:
        if self.auditor is None or not hasattr(self.auditor, "audit_event"):
            return
        ctx = dict(audit_context or {})
        correlation = dict(manifest.get("correlation") or {})

        def pick(key: str) -> str:
            value = ctx.get(key)
            if value in (None, ""):
                value = correlation.get(key)
            if value in (None, ""):
                value = manifest.get(key)
            return str(value or "")

        is_log_like = manifest.get("kind") in {"log", "rosbag"}
        mission_id = manifest.get("mission_id") or pick("mission_id")
        self.auditor.audit_event(
            tenant_id=manifest["tenant_id"],
            session_id=pick("session_id"),
            run_id=pick("run_id"),
            work_request_id=pick("work_request_id"),
            work_set_id=pick("work_set_id"),
            job_id=manifest.get("job_id") or pick("job_id"),
            mission_id=mission_id,
            plan_id=pick("plan_id"),
            step_id=manifest.get("step_id") or pick("step_id"),
            device_id=manifest["device_id"],
            tool=str(ctx.get("tool") or "artifact.spool"),
            capability=str(ctx.get("capability") or f"artifact.{manifest['kind']}"),
            canonical_hash=str(ctx.get("canonical_hash") or ""),
            risk=str(ctx.get("risk") or ("maintenance" if is_log_like else "media")),
            catalog_version=str(ctx.get("catalog_version") or ""),
            mission_version="mission/v1" if mission_id else "",
            decision_id=str(ctx.get("decision_id") or ""),
            decision_version=ctx.get("decision_version", 0) or 0,
            grant_id=str(ctx.get("grant_id") or ""),
            result=str(ctx.get("result") or "artifact_stored"),
            artifact_refs=[
                {
                    "artifact_id": manifest["artifact_id"],
                    "kind": manifest["kind"],
                    "content_type": manifest["content_type"],
                    "size_bytes": manifest["size_bytes"],
                    "sha256": manifest["sha256"],
                    "storage": manifest["storage"],
                }
            ],
        )

    def list_pending(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.lock:
            now = self._ts()
            rows = self.conn.execute(
                """
                SELECT * FROM artifacts
                WHERE storage_status IN ('pending', 'failed')
                  AND next_retry_at <= ?
                ORDER BY created_at
                LIMIT ?
                """,
                (now, int(limit)),
            ).fetchall()
            return [self._row_to_manifest(r) for r in rows]

    def _sync_manifest_upload_locked(self, artifact_id: str) -> dict[str, Any]:
        row = self.conn.execute(
            "SELECT * FROM artifacts WHERE artifact_id=?", (artifact_id,)
        ).fetchone()
        if row is None:
            raise FileNotFoundError(f"unknown artifact {artifact_id!r}")
        manifest = self._row_to_manifest(row)
        manifest["storage"]["provider"] = row["storage_provider"]
        manifest["storage"]["key"] = row["storage_key"]
        manifest["storage"]["status"] = row["storage_status"]
        manifest["upload"] = {
            "upload_id": row["upload_id"],
            "chunk_size": int(row["chunk_size"]),
            "received_chunks": json.loads(row["received_chunks_json"]),
        }
        self.conn.execute(
            "UPDATE artifacts SET manifest_json=? WHERE artifact_id=?",
            (
                json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                artifact_id,
            ),
        )
        return manifest

    def begin_upload(self, artifact_id: str, upload_id: str, chunk_size: int) -> dict[str, Any]:
        if not upload_id:
            raise ArtifactConflict("upload_id must be non-empty")
        if not isinstance(chunk_size, int) or chunk_size < 0:
            raise ArtifactConflict("chunk_size must be a non-negative integer")
        with self.lock:
            now = self._ts()
            self.conn.execute(
                "UPDATE artifacts SET storage_status='uploading', upload_id=?, "
                "chunk_size=?, leased_at=?, updated_at=? WHERE artifact_id=?",
                (upload_id, chunk_size, now, now, artifact_id),
            )
            manifest = self._sync_manifest_upload_locked(artifact_id)
            self.conn.commit()
            return manifest

    def mark_chunk_received(
        self, artifact_id: str, chunk_index: int, *, total_chunks: int | None = None
    ) -> dict[str, Any]:
        if not isinstance(chunk_index, int) or chunk_index < 0:
            raise ArtifactConflict("chunk_index must be a non-negative integer")
        if total_chunks is not None and (
            not isinstance(total_chunks, int) or total_chunks <= 0 or chunk_index >= total_chunks
        ):
            raise ArtifactConflict("chunk_index is outside the known total_chunks range")
        with self.lock:
            row = self.conn.execute(
                "SELECT received_chunks_json FROM artifacts WHERE artifact_id=?",
                (artifact_id,),
            ).fetchone()
            if row is None:
                raise FileNotFoundError(f"unknown artifact {artifact_id!r}")
            received = json.loads(row["received_chunks_json"])
            if chunk_index in received:
                raise ArtifactConflict(f"chunk {chunk_index} is already recorded")
            received.append(chunk_index)
            received.sort()
            now = self._ts()
            self.conn.execute(
                "UPDATE artifacts SET received_chunks_json=?, updated_at=? WHERE artifact_id=?",
                (json.dumps(received), now, artifact_id),
            )
            manifest = self._sync_manifest_upload_locked(artifact_id)
            self.conn.commit()
            return manifest

    def _record_upload_failure(
        self, row: dict[str, Any], error: BaseException, attempt: int
    ) -> None:
        now_dt = self._clock()
        backoff_s = min(
            float(self.upload_backoff_max_s),
            float(self.upload_backoff_base_s) * float(2 ** max(0, attempt - 1)),
        )
        next_at = (now_dt + timedelta(seconds=backoff_s)).isoformat()
        now = now_dt.isoformat()
        message = sanitize_error_text(error)
        self.conn.execute(
            """
            UPDATE artifacts
            SET storage_status='failed', last_error=?, next_retry_at=?,
                leased_at=NULL, updated_at=?
            WHERE artifact_id=?
            """,
            (message, next_at, now, row["artifact_id"]),
        )
        manifest = self._row_to_manifest(row)
        event_ref = {
            "artifact_id": row["artifact_id"],
            "kind": row["kind"],
            "content_type": row["content_type"],
            "sha256": row["sha256"],
            "size_bytes": row["size_bytes"],
            "storage_provider": row["storage_provider"],
            "storage_key": row["storage_key"],
            "storage_status": "failed",
        }
        self.outbox.append_event(
            {
                "event_type": "artifact.upload_failed",
                "occurred_at": now,
                "source": {
                    "product": "nereidagent",
                    "device_id": row["device_id"],
                    "edge_id": row["edge_id"],
                },
                "tenant_id": row["tenant_id"],
                "correlation": dict(manifest.get("correlation") or {}),
                "mission_id": row["mission_id"],
                "step_id": row["step_id"],
                "state": "failed",
                "error": {
                    "code": getattr(error, "code", "artifact_upload_failed"),
                    "message": message,
                },
                "artifact_refs": [event_ref],
            },
            commit=False,
            default_source={
                "product": "nereidagent",
                "device_id": row["device_id"],
                "edge_id": row["edge_id"],
            },
            default_tenant_id=row["tenant_id"],
        )
        self.conn.commit()

    @staticmethod
    def _validate_storage_key(value: str) -> str:
        key = str(value)
        if not key:
            raise ArtifactUploadError("uploader storage_key must be non-empty")
        if "?" in key or "#" in key or _SECRET_QUERY_RE.search(key):
            raise ArtifactUploadError(
                "uploader storage_key must be a stable key, not a signed URL or secret-bearing reference"
            )
        return key

    def dispatch_pending_artifacts(
        self, uploader: ArtifactUploader | Any, *, limit: int = 100
    ) -> dict[str, Any]:
        with self.lock:
            now_dt = self._clock()
            now = now_dt.isoformat()
            lease_cutoff = (
                now_dt - timedelta(seconds=self.lease_duration_s)
            ).isoformat()
            rows = self.conn.execute(
                """
                SELECT * FROM artifacts
                WHERE (
                        (storage_status IN ('pending', 'failed') AND next_retry_at <= ?)
                     OR (storage_status = 'uploading' AND leased_at <= ?)
                  )
                ORDER BY created_at
                LIMIT ?
                """,
                (now, lease_cutoff, int(limit)),
            ).fetchall()
            claimed: list[dict[str, Any]] = []
            for row in rows:
                cur = self.conn.execute(
                    """
                    UPDATE artifacts
                    SET storage_status='uploading', leased_at=?,
                        attempts=attempts + 1, updated_at=?
                    WHERE artifact_id=?
                      AND (
                            storage_status IN ('pending', 'failed')
                         OR (storage_status = 'uploading' AND leased_at <= ?)
                      )
                    """,
                    (now, now, row["artifact_id"], lease_cutoff),
                )
                if cur.rowcount == 1:
                    fresh = self.conn.execute(
                        "SELECT * FROM artifacts WHERE artifact_id=?",
                        (row["artifact_id"],),
                    ).fetchone()
                    claimed.append(dict(fresh))
            self.conn.commit()

        succeeded: list[str] = []
        failed: list[dict[str, str]] = []
        for row in claimed:
            artifact_id = row["artifact_id"]
            manifest = self._row_to_manifest(row)
            try:
                with self.open_bytes(artifact_id) as file_obj:
                    receipt = uploader.upload(manifest, file_obj)
                if not isinstance(receipt, dict):
                    raise ArtifactUploadError(
                        "uploader receipt must be an object with verified sha256/size_bytes"
                    )
                if receipt.get("sha256") != row["sha256"]:
                    raise ArtifactUploadError("uploader receipt sha256 does not match local hash")
                if receipt.get("size_bytes") is None or int(receipt["size_bytes"]) != row["size_bytes"]:
                    raise ArtifactUploadError("uploader receipt size_bytes does not match local size")

                upload_id = str(receipt.get("upload_id") or row["upload_id"] or "")
                chunk_size = int(receipt.get("chunk_size") or row["chunk_size"] or 0)
                received = receipt.get("received_chunks")
                if received is None:
                    received = json.loads(row["received_chunks_json"])
                provider = str(receipt.get("storage_provider") or row["storage_provider"])
                storage_key = self._validate_storage_key(
                    str(receipt.get("storage_key") or row["storage_key"])
                )
                now = self._ts()
                with self.lock:
                    self.conn.execute(
                        """
                        UPDATE artifacts
                        SET storage_status='available', storage_provider=?, storage_key=?,
                            upload_id=?, chunk_size=?, received_chunks_json=?,
                            last_error='', next_retry_at=?, leased_at=NULL, acked_at=?,
                            updated_at=?
                        WHERE artifact_id=?
                        """,
                        (
                            provider,
                            storage_key,
                            upload_id,
                            chunk_size,
                            json.dumps(list(received)),
                            now,
                            now,
                            now,
                            artifact_id,
                        ),
                    )
                    # Update the persisted manifest to the same available state.
                    manifest["storage"]["provider"] = provider
                    manifest["storage"]["key"] = storage_key
                    manifest["storage"]["status"] = "available"
                    manifest["upload"] = {
                        "upload_id": upload_id,
                        "chunk_size": chunk_size,
                        "received_chunks": list(received),
                    }
                    self.conn.execute(
                        "UPDATE artifacts SET manifest_json=? WHERE artifact_id=?",
                        (json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")), artifact_id),
                    )
                    correlation = dict(manifest.get("correlation") or {})
                    event = {
                        "event_type": "artifact.available",
                        "occurred_at": now,
                        "source": {
                            "product": "nereidagent",
                            "device_id": row["device_id"],
                            "edge_id": row["edge_id"],
                        },
                        "tenant_id": row["tenant_id"],
                        "correlation": correlation,
                        "mission_id": row["mission_id"],
                        "step_id": row["step_id"],
                        "state": "available",
                        "artifact_refs": [artifact_ref_from_manifest(manifest)],
                    }
                    self.outbox.append_event(
                        event,
                        commit=False,
                        default_source={
                            "product": "nereidagent",
                            "device_id": row["device_id"],
                            "edge_id": row["edge_id"],
                        },
                        default_tenant_id=row["tenant_id"],
                    )
                    self.conn.commit()
                succeeded.append(artifact_id)
            except Exception as exc:  # noqa: BLE001 - retry state must persist
                with self.lock:
                    fresh = self.get_row(artifact_id) or row
                    self._record_upload_failure(fresh, exc, int(fresh["attempts"]))
                failed.append({"artifact_id": artifact_id, "error": sanitize_error_text(exc)})

        return {
            "claimed": len(claimed),
            "succeeded": succeeded,
            "failed": failed,
            "succeeded_count": len(succeeded),
            "failed_count": len(failed),
        }

    def cleanup_uploaded_spool(
        self,
        policy: ArtifactRetentionPolicy | None = None,
        *,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Delete local spool copies of uploaded artifacts according to policy.

        Never selects unuploaded rows; requires ``storage_status='available'``,
        a durable ``acked_at`` timestamp, and an elapsed retention window for the
        manifest's retention class. The DB manifest and remote storage reference
        remain intact so audit/event references stay resolvable.
        """
        active_policy = policy or ArtifactRetentionPolicy.from_env()
        removed: list[str] = []
        errors: list[dict[str, str]] = []
        with self.lock:
            now_dt = self._clock()
            rows = self.conn.execute(
                "SELECT * FROM artifacts WHERE storage_status='available' "
                "AND acked_at IS NOT NULL AND acked_at != '' ORDER BY acked_at"
            ).fetchall()
            for raw_row in rows:
                if len(removed) >= int(limit):
                    break
                row = dict(raw_row)
                if (
                    row["storage_provider"] == "local-spool"
                    and not active_policy.cleanup_local_spool_provider
                ):
                    continue
                try:
                    manifest = self._row_to_manifest(row)
                    acked_at = _parse_iso_timestamp(str(row["acked_at"]))
                    retain_s = active_policy.seconds_for(
                        str(manifest.get("retention_class") or "standard")
                    )
                    if (now_dt - acked_at).total_seconds() < retain_s:
                        continue
                    path = self.spool.resolve(row["local_path"])
                    if path.exists():
                        path.unlink()
                        directory = path.parent
                        if directory.exists() and not any(directory.iterdir()):
                            directory.rmdir()
                    removed.append(row["artifact_id"])
                except Exception as exc:  # noqa: BLE001 - cleanup continues per row
                    errors.append(
                        {"artifact_id": row["artifact_id"], "error": sanitize_error_text(exc)}
                    )
        return {
            "removed": removed,
            "removed_count": len(removed),
            "errors": errors,
            "checked": len(rows),
        }

    #: Explicit alias for operators/tests describing the retention hook.
    apply_retention_policy = cleanup_uploaded_spool
