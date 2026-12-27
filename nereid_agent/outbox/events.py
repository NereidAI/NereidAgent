# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Ordered durable Agent event/audit outbox.

The store uses the same SQLite conventions as :class:`MissionStore`: one
shared connection guarded by a reentrant lock, WAL/busy timeout configured by
the migration connector, and append-only outbox rows. Event envelopes follow
``agent-event-v1.schema.json``; no large inline bytes are allowed.
"""
from __future__ import annotations

import hashlib
import json
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Protocol

#: Exact event envelope coordinate from the Pilot normative contract.
EVENT_VERSION = "nereid.event/v1"

#: Published event_type enum (agent-event-v1.schema.json).
EVENT_TYPES = frozenset(
    {
        "agent.accepted",
        "agent.rejected",
        "mission.accepted",
        "mission.persisted",
        "mission.started",
        "mission.step.started",
        "mission.step.succeeded",
        "mission.step.failed",
        "mission.step.retrying",
        "mission.step.skipped",
        "mission.safety_paused",
        "mission.completed",
        "mission.partial",
        "mission.failed",
        "mission.canceled",
        "mission.expired",
        "audit.record",
        "artifact.available",
        "artifact.upload_failed",
    }
)

#: Default maximum canonical event JSON size. Artifact bytes belong in the
#: filesystem spool and are represented by metadata/hashes only.
DEFAULT_MAX_EVENT_BYTES = 65_536

_INLINE_BYTE_KEYS = frozenset({"content_base64", "data_base64", "bytes", "content_bytes"})


class OutboxError(ValueError):
    """Base class for outbox validation/conflict errors."""

    code = "outbox_error"


class EventConflict(OutboxError):
    """Same stable event_id was reused with a different canonical body."""

    code = "event_conflict"


class EventTransport(Protocol):
    """Injectable northbound transport (tests use a fake)."""

    def send(self, event: dict[str, Any]) -> Any: ...


def canonical_event_json(event: dict[str, Any]) -> str:
    """Deterministic compact JSON used for size checks and conflict hashes."""
    return json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _utc_now(clock: Callable[[], datetime] | None) -> str:
    moment = (clock or (lambda: datetime.now(timezone.utc)))()
    return moment.isoformat()


def _contains_inline_bytes(value: Any, path: str = "$") -> str | None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _INLINE_BYTE_KEYS:
                return f"{path}.{key}"
            found = _contains_inline_bytes(item, f"{path}.{key}")
            if found:
                return found
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found = _contains_inline_bytes(item, f"{path}[{index}]")
            if found:
                return found
    return None


def normalize_agent_event(
    envelope: dict[str, Any],
    *,
    clock: Callable[[], datetime] | None = None,
    default_source: dict[str, str] | None = None,
    default_tenant_id: str = "",
    max_event_bytes: int = DEFAULT_MAX_EVENT_BYTES,
) -> dict[str, Any]:
    """Validate and normalize an ``agent-event/v1`` envelope.

    ``event_id`` and ``occurred_at`` are generated when omitted by an internal
    caller, but the normative required fields are always present in the
    returned record. Unknown optional fields are preserved for forward
    compatibility; required values are checked locally because the runtime
    intentionally does not depend on ``jsonschema``.
    """
    if not isinstance(envelope, dict):
        raise OutboxError("event envelope must be an object")

    event = dict(envelope)
    event["event_version"] = event.get("event_version") or EVENT_VERSION
    if event["event_version"] != EVENT_VERSION:
        raise OutboxError(
            f"event_version must be {EVENT_VERSION!r}, got {event['event_version']!r}"
        )

    event_type = event.get("event_type")
    if event_type not in EVENT_TYPES:
        raise OutboxError(f"invalid event_type {event_type!r}")

    event_id = str(event.get("event_id") or str(uuid.uuid4()))
    if not event_id:
        raise OutboxError("event_id must be a non-empty string")
    event["event_id"] = event_id

    event["occurred_at"] = str(event.get("occurred_at") or _utc_now(clock))
    if not isinstance(event["occurred_at"], str) or "T" not in event["occurred_at"]:
        # datetime.isoformat always contains T; reject obvious non-timestamps.
        raise OutboxError("occurred_at must be an ISO-8601 date-time string")

    source = dict(event.get("source") or {})
    defaults = default_source or {}
    source.setdefault("product", defaults.get("product", "nereidagent"))
    source.setdefault("device_id", defaults.get("device_id", ""))
    source.setdefault("edge_id", defaults.get("edge_id", "edge-local"))
    if source.get("product") not in ("nereidagent", "nereidpilot"):
        raise OutboxError("source.product must be nereidagent or nereidpilot")
    for key in ("device_id", "edge_id"):
        if not str(source.get(key) or ""):
            raise OutboxError(f"source.{key} must be a non-empty string")
    event["source"] = source

    tenant_id = str(event.get("tenant_id") or default_tenant_id)
    if not tenant_id:
        raise OutboxError("tenant_id must be a non-empty string")
    event["tenant_id"] = tenant_id

    correlation = event.get("correlation")
    if correlation is None:
        correlation = {}
    if not isinstance(correlation, dict):
        raise OutboxError("correlation must be an object")
    event["correlation"] = correlation

    if "seq" in event and not isinstance(event["seq"], int):
        raise OutboxError("seq must be an integer")
    if "canonical_hash" in event and event["canonical_hash"]:
        digest = str(event["canonical_hash"])
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise OutboxError("canonical_hash must be empty or 64 lowercase hex chars")
    if event.get("risk") is None:
        event.pop("risk", None)
    elif event["risk"] not in {"read", "write", "stop", "media", "maintenance"}:
        raise OutboxError(f"invalid event risk {event['risk']!r}")
    refs = event.get("artifact_refs", [])
    if refs is None:
        refs = []
    if not isinstance(refs, list) or any(not isinstance(ref, dict) for ref in refs):
        raise OutboxError("artifact_refs must be an array of objects")
    event["artifact_refs"] = refs

    inline_path = _contains_inline_bytes(event)
    if inline_path:
        raise OutboxError(
            f"inline byte field is not allowed in event envelope at {inline_path}; "
            "store bytes in the artifact spool and send metadata/hash refs only"
        )

    encoded = canonical_event_json(event)
    if len(encoded.encode("utf-8")) > max_event_bytes:
        raise OutboxError(
            f"event JSON is {len(encoded.encode('utf-8'))} bytes, over the "
            f"{max_event_bytes}-byte outbox limit; use artifact_refs"
        )
    return event


def aggregate_key_for(mission_id: str = "", edge_id: str = "edge-local") -> str:
    """Per-Mission ordering when present, otherwise per Agent/edge ordering."""
    return f"mission:{mission_id}" if mission_id else f"agent:{edge_id or 'edge-local'}"


class EventOutboxStore:
    """Repository/dispatcher over ``event_outbox`` and ``audit_outbox``."""

    def __init__(
        self,
        conn: Any,
        *,
        clock: Callable[[], datetime] | None = None,
        lock: threading.RLock | None = None,
        db_path: str | None = None,
        max_event_bytes: int = DEFAULT_MAX_EVENT_BYTES,
        lease_duration_s: float = 300.0,
    ) -> None:
        self.conn = conn
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.lock = lock or threading.RLock()
        self.db_path = str(db_path) if db_path else None
        self.max_event_bytes = max_event_bytes
        self.lease_duration_s = lease_duration_s

    @classmethod
    def open(cls, db_path: str, *, clock: Callable[[], datetime] | None = None) -> "EventOutboxStore":
        from ..missions.migrate import connect as connect_sqlite

        return cls(connect_sqlite(db_path), clock=clock, db_path=str(db_path))

    def close(self) -> None:
        self.conn.close()

    def _ts(self) -> str:
        return self._clock().isoformat()

    # -- event repository -------------------------------------------------
    def append_event(
        self,
        envelope: dict[str, Any],
        *,
        commit: bool = True,
        default_source: dict[str, str] | None = None,
        default_tenant_id: str = "",
    ) -> dict[str, Any]:
        """Normalize, assign per-aggregate seq, and persist before return."""
        with self.lock:
            event = normalize_agent_event(
                envelope,
                clock=self._clock,
                default_source=default_source,
                default_tenant_id=default_tenant_id,
                max_event_bytes=self.max_event_bytes,
            )
            mission_id = str(event.get("mission_id") or "")
            edge_id = str(event["source"].get("edge_id") or "edge-local")
            aggregate_key = aggregate_key_for(mission_id, edge_id)

            existing = self.conn.execute(
                "SELECT * FROM event_outbox WHERE event_id = ?",
                (event["event_id"],),
            ).fetchone()
            if existing is not None:
                prior = json.loads(existing["event_json"])
                candidate = dict(event)
                candidate.pop("seq", None)
                prior_without_seq = dict(prior)
                prior_without_seq.pop("seq", None)
                if canonical_event_json(candidate) != canonical_event_json(prior_without_seq):
                    raise EventConflict(
                        f"event_id {event['event_id']!r} reused with a different body"
                    )
                return self._event_row(existing)

            seq_row = self.conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq "
                "FROM event_outbox WHERE aggregate_key = ?",
                (aggregate_key,),
            ).fetchone()
            seq = int(seq_row["next_seq"])
            event["seq"] = seq
            now = self._ts()
            encoded = canonical_event_json(event)
            self.conn.execute(
                """
                INSERT INTO event_outbox (
                    event_id, aggregate_key, seq, event_type, mission_id, state,
                    event_json, status, attempts, last_error,
                    available_at, leased_at, acked_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 0, '', ?, NULL, NULL, ?, ?)
                """,
                (
                    event["event_id"],
                    aggregate_key,
                    seq,
                    event["event_type"],
                    mission_id,
                    str(event.get("state") or ""),
                    encoded,
                    now,
                    now,
                    now,
                ),
            )
            if commit:
                self.conn.commit()
            row = self.conn.execute(
                "SELECT * FROM event_outbox WHERE event_id = ?", (event["event_id"],)
            ).fetchone()
            return self._event_row(row)

    @staticmethod
    def _event_row(row: Any) -> dict[str, Any]:
        item = dict(row)
        item["event"] = json.loads(item.pop("event_json"))
        return item

    def get_by_event_id(self, event_id: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM event_outbox WHERE event_id = ?", (event_id,)
            ).fetchone()
            return self._event_row(row) if row else None

    def list_pending(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.conn.execute(
                """
                SELECT * FROM event_outbox
                WHERE status IN ('pending', 'failed')
                ORDER BY aggregate_key, seq
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
            return [self._event_row(r) for r in rows]

    def list_for_aggregate(self, aggregate_key: str) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM event_outbox WHERE aggregate_key = ? "
                "ORDER BY seq",
                (aggregate_key,),
            ).fetchall()
            return [self._event_row(r) for r in rows]

    def claim_pending(
        self, limit: int = 100, *, aggregate_key: str | None = None
    ) -> list[dict[str, Any]]:
        """Claim the first unacked due event per aggregate.

        A later event is never claimed while an earlier event for the same
        aggregate is unacked, leased, or waiting for retry.
        """
        with self.lock:
            now_dt = self._clock()
            now = now_dt.isoformat()
            lease_cutoff = (
                now_dt - timedelta(seconds=self.lease_duration_s)
            ).isoformat()
            aggregate_filter = "AND e.aggregate_key = ?" if aggregate_key is not None else ""
            params: list[Any] = [now, lease_cutoff]
            if aggregate_key is not None:
                params.append(aggregate_key)
            params.append(int(limit))
            rows = self.conn.execute(
                f"""
                SELECT e.* FROM event_outbox e
                WHERE (
                        (e.status IN ('pending', 'failed') AND e.available_at <= ?)
                     OR (e.status = 'leased' AND e.leased_at <= ?)
                  )
                  {aggregate_filter}
                  AND NOT EXISTS (
                      SELECT 1 FROM event_outbox p
                      WHERE p.aggregate_key = e.aggregate_key
                        AND p.seq < e.seq
                        AND p.status != 'acked'
                  )
                ORDER BY e.aggregate_key, e.seq
                LIMIT ?
                """,
                tuple(params),
            ).fetchall()
            claimed: list[dict[str, Any]] = []
            for row in rows:
                cur = self.conn.execute(
                    """
                    UPDATE event_outbox
                    SET status = 'leased', leased_at = ?, attempts = attempts + 1,
                        updated_at = ?
                    WHERE id = ?
                      AND (
                            status IN ('pending', 'failed')
                         OR (status = 'leased' AND leased_at <= ?)
                      )
                    """,
                    (now, now, row["id"], lease_cutoff),
                )
                if cur.rowcount == 1:
                    fresh = self.conn.execute(
                        "SELECT * FROM event_outbox WHERE id = ?", (row["id"],)
                    ).fetchone()
                    if fresh["event_type"] == "audit.record":
                        # Keep the audit-only replay row synchronized with its
                        # ordered event_outbox representation in this tx.
                        self.conn.execute(
                            """
                            UPDATE audit_outbox
                            SET status='leased', leased_at=?,
                                attempts=attempts + 1, updated_at=?
                            WHERE event_id=?
                            """,
                            (now, now, fresh["event_id"]),
                        )
                    claimed.append(self._event_row(fresh))
            self.conn.commit()
            return claimed

    def mark_acked(self, event_id: str) -> dict[str, Any]:
        with self.lock:
            now = self._ts()
            self.conn.execute(
                "UPDATE event_outbox SET status='acked', acked_at=?, leased_at=NULL, "
                "updated_at=?, last_error='' WHERE event_id=?",
                (now, now, event_id),
            )
            row = self.conn.execute(
                "SELECT * FROM event_outbox WHERE event_id=?", (event_id,)
            ).fetchone()
            if row is not None and row["event_type"] == "audit.record":
                self.conn.execute(
                    """
                    UPDATE audit_outbox
                    SET status='acked', acked_at=?, leased_at=NULL,
                        last_error='', updated_at=?
                    WHERE event_id=?
                    """,
                    (now, now, event_id),
                )
            self.conn.commit()
            return self._event_row(row)

    def mark_failed(
        self,
        event_id: str,
        error: str | Exception,
        next_attempt_at: str | None = None,
    ) -> dict[str, Any]:
        message = str(error)
        with self.lock:
            now = self._ts()
            available_at = next_attempt_at or now
            self.conn.execute(
                "UPDATE event_outbox SET status='failed', last_error=?, "
                "available_at=?, leased_at=NULL, updated_at=? WHERE event_id=?",
                (message, available_at, now, event_id),
            )
            row = self.conn.execute(
                "SELECT * FROM event_outbox WHERE event_id=?", (event_id,)
            ).fetchone()
            if row is not None and row["event_type"] == "audit.record":
                self.conn.execute(
                    """
                    UPDATE audit_outbox
                    SET status='failed', last_error=?, available_at=?,
                        leased_at=NULL, updated_at=?
                    WHERE event_id=?
                    """,
                    (message, available_at, now, event_id),
                )
            self.conn.commit()
            return self._event_row(row)

    def replay_pending(
        self,
        transport: EventTransport | Any,
        *,
        limit: int = 100,
        failure_next_attempt_at: Callable[[dict[str, Any], int], str] | None = None,
    ) -> dict[str, Any]:
        """Claim and send pending ordered events through an injected transport."""
        acked: list[str] = []
        failed: list[dict[str, str]] = []
        heads = self.claim_pending(limit=limit)
        processed = len(heads)
        for head in heads:
            item = head
            while True:
                event = item["event"]
                event_id = item["event_id"]
                try:
                    transport.send(event)
                except Exception as exc:  # noqa: BLE001 - recorded for replay
                    next_at = None
                    if failure_next_attempt_at is not None:
                        next_at = failure_next_attempt_at(item, int(item["attempts"]))
                    self.mark_failed(event_id, exc, next_at)
                    failed.append({"event_id": event_id, "error": str(exc)})
                    # Stop this aggregate in this pass. Its failed head remains
                    # unacked and blocks later events until a later replay.
                    break
                self.mark_acked(event_id)
                acked.append(event_id)

                if processed >= limit:
                    break
                next_rows = self.claim_pending(
                    limit=1, aggregate_key=item["aggregate_key"]
                )
                if not next_rows:
                    break
                item = next_rows[0]
                processed += 1
        return {
            "claimed": processed,
            "acked": acked,
            "failed": failed,
            "acked_count": len(acked),
            "failed_count": len(failed),
        }

    # -- audit outbox -----------------------------------------------------
    def insert_audit_record(
        self, record: dict[str, Any], *, commit: bool = True
    ) -> dict[str, Any]:
        """Dual-write a complete audit-v2 JSON record and audit.event outbox."""
        if not isinstance(record, dict):
            raise OutboxError("audit record must be an object")
        if record.get("audit_version") != 2:
            raise OutboxError("audit record audit_version must be 2")
        forbidden = {
            "token",
            "access_token",
            "authorization",
            "password",
            "secret",
            "api_key",
            "cookie",
            "set_cookie",
        }
        present = forbidden.intersection(record)
        if present:
            raise OutboxError(
                f"audit record contains forbidden secret field(s): {sorted(present)}"
            )

        with self.lock:
            seq_row = self.conn.execute(
                "SELECT COALESCE(MAX(audit_seq), 0) + 1 AS next_seq FROM audit_outbox"
            ).fetchone()
            audit_seq = int(seq_row["next_seq"])
            event_id = f"audit-{audit_seq:06d}"
            encoded = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            record_hash = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
            now = self._ts()
            self.conn.execute(
                """
                INSERT INTO audit_outbox (
                    audit_seq, event_id, audit_json, record_hash, status,
                    attempts, last_error, available_at, leased_at, acked_at,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'pending', 0, '', ?, NULL, NULL, ?, ?)
                """,
                (audit_seq, event_id, encoded, record_hash, now, now, now),
            )

            correlation: dict[str, Any] = {}
            for key in (
                "session_id",
                "run_id",
                "work_request_id",
                "work_set_id",
                "job_id",
                "plan_id",
                "mission_id",
                "step_id",
                "grant_id",
            ):
                if record.get(key):
                    correlation[key] = record[key]
            event = normalize_agent_event(
                {
                    "event_id": event_id,
                    "event_type": "audit.record",
                    "occurred_at": record.get("timestamp") or now,
                    "source": {
                        "product": "nereidagent",
                        "device_id": str(record.get("device_id") or "device-local"),
                        "edge_id": "edge-local",
                    },
                    "tenant_id": str(record.get("tenant_id") or "tenant-local"),
                    "correlation": correlation,
                    "mission_id": str(record.get("mission_id") or ""),
                    "step_id": str(record.get("step_id") or ""),
                    "capability": str(record.get("capability") or ""),
                    "canonical_hash": str(record.get("canonical_hash") or ""),
                    "risk": str(record.get("risk") or "") or None,
                    "result": {"result": record.get("result", "")},
                    "error": (
                        {"code": record["error_code"], "message": ""}
                        if record.get("error_code")
                        else None
                    ),
                    "artifact_refs": record.get("artifact_refs") or [],
                },
                clock=self._clock,
            )
            mission_id = str(event.get("mission_id") or "")
            aggregate_key = aggregate_key_for(mission_id, "edge-local")
            seq_row = self.conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq "
                "FROM event_outbox WHERE aggregate_key = ?",
                (aggregate_key,),
            ).fetchone()
            event["seq"] = int(seq_row["next_seq"])
            event_json = canonical_event_json(event)
            self.conn.execute(
                """
                INSERT INTO event_outbox (
                    event_id, aggregate_key, seq, event_type, mission_id, state,
                    event_json, status, attempts, last_error,
                    available_at, leased_at, acked_at, created_at, updated_at
                ) VALUES (?, ?, ?, 'audit.record', ?, '', ?, 'pending', 0, '',
                          ?, NULL, NULL, ?, ?)
                """,
                (
                    event_id,
                    aggregate_key,
                    event["seq"],
                    mission_id,
                    event_json,
                    now,
                    now,
                    now,
                ),
            )
            if commit:
                self.conn.commit()
            row = self.conn.execute(
                "SELECT * FROM audit_outbox WHERE audit_seq=?", (audit_seq,)
            ).fetchone()
            return dict(row)

    def list_audit(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM audit_outbox ORDER BY audit_seq LIMIT ?", (limit,)
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["audit"] = json.loads(item.pop("audit_json"))
                result.append(item)
            return result
