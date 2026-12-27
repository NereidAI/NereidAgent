# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Media/maintenance capability executors and explicit producer adapters.

The three published ``media-capabilities/v1@1.0.0`` capabilities are executed
by :class:`MediaExecutor`. Bytes come from an explicitly registered
:class:`MediaProducer` adapter keyed by device id; a device/capability without
a registered producer fails closed. The deterministic local producer in this
module emits clearly marked synthetic bytes for tests and offline closed
loops. It never claims to be hardware/camera evidence; production deployments
must inject a real local/media producer adapter.
"""
from __future__ import annotations

import hashlib
import os
import re
import struct
import zlib
from dataclasses import dataclass
from typing import Any, BinaryIO, Protocol

from .capabilities.canonical import CanonicalError, canonical_json
from .capabilities.media_catalog import (
    MEDIA_CAPABILITIES,
    MEDIA_CATALOG_COORDINATE,
    normalize_media_params,
)
from .outbox.artifacts import ArtifactStore, ArtifactSpool, artifact_ref_from_manifest

_ARTIFACT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class MediaCapabilityError(Exception):
    """Structured fail-closed media/maintenance execution error."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class MediaProduced:
    """One produced artifact payload before it is spooled/hashed."""

    content: bytes | BinaryIO
    kind: str
    content_type: str
    retention_class: str = "standard"
    name: str = ""
    alias: str = ""


class MediaProducer(Protocol):
    """Explicit per-device producer adapter boundary."""

    name: str

    def supports(self, capability: str) -> bool: ...

    def produce(
        self, capability: str, params: dict[str, Any], context: dict[str, Any]
    ) -> MediaProduced | list[MediaProduced]: ...


class MediaProducerRegistry:
    """Device-id -> producer adapter registry with fail-closed resolution."""

    def __init__(
        self, producers: dict[str, MediaProducer] | None = None
    ) -> None:
        self._by_device: dict[str, MediaProducer] = dict(producers or {})

    def register(self, device_id: str, producer: MediaProducer) -> None:
        if not isinstance(device_id, str) or not device_id:
            raise MediaCapabilityError(
                "invalid_media_adapter", "media adapter device_id must be non-empty"
            )
        if device_id in self._by_device:
            raise MediaCapabilityError(
                "duplicate_media_adapter",
                f"duplicate media adapter registration for device {device_id!r}",
            )
        if not hasattr(producer, "supports") or not hasattr(producer, "produce"):
            raise MediaCapabilityError(
                "invalid_media_adapter", "media producer must implement supports/produce"
            )
        self._by_device[device_id] = producer

    @property
    def devices(self) -> list[str]:
        return sorted(self._by_device)

    def producer_for(self, device_id: str, capability: str) -> MediaProducer | None:
        producer = self._by_device.get(device_id)
        if producer is None:
            producer = self._by_device.get("*")
        if producer is None or not producer.supports(capability):
            return None
        return producer


class MediaExecutor:
    """Execute media/maintenance Mission steps into Artifact v1 records."""

    def __init__(
        self,
        artifact_store: ArtifactStore,
        producers: MediaProducerRegistry | None = None,
    ) -> None:
        self.artifact_store = artifact_store
        self.producers = producers or MediaProducerRegistry()

    def execute(self, step: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
        capability = str(step.get("capability") or "")
        spec = MEDIA_CAPABILITIES.get(capability)
        if spec is None:
            raise MediaCapabilityError(
                "unknown_capability", f"unknown media capability {capability!r}"
            )
        if step.get("risk") != spec.risk:
            raise MediaCapabilityError(
                "risk_mismatch",
                f"{capability!r} requires risk {spec.risk!r}, got {step.get('risk')!r}",
            )
        try:
            params = normalize_media_params(capability, step.get("params") or {})
        except CanonicalError as exc:
            raise MediaCapabilityError(
                getattr(exc, "code", "invalid_params"), str(exc)
            ) from exc

        device_id = str(context.get("device_id") or "")
        if not device_id:
            raise MediaCapabilityError(
                "invalid_context", "media execution requires device_id in context"
            )
        tenant_id = str(context.get("tenant_id") or "")
        if not tenant_id:
            raise MediaCapabilityError(
                "invalid_context", "media execution requires tenant_id in context"
            )
        producer = self.producers.producer_for(device_id, capability)
        if producer is None:
            raise MediaCapabilityError(
                "media_adapter_unavailable",
                f"device {device_id!r} has no configured media adapter for "
                f"{capability!r}; refusing to fabricate capture evidence",
            )
        try:
            produced = producer.produce(capability, params, context)
        except MediaCapabilityError:
            raise
        except Exception as exc:  # noqa: BLE001 - surfaced as structured step error
            raise MediaCapabilityError(
                getattr(exc, "code", "media_producer_failed"),
                f"media producer {getattr(producer, 'name', 'unknown')!r} failed: {exc}",
            ) from exc
        outputs = list(produced) if isinstance(produced, (list, tuple)) else [produced]
        if not outputs:
            raise MediaCapabilityError(
                "media_producer_failed", "media producer returned no artifacts"
            )

        correlation = _artifact_correlation(context)
        raw_correlation = context.get("correlation")
        correlation_edge = (
            raw_correlation.get("edge_id")
            if isinstance(raw_correlation, dict)
            else ""
        )
        edge_id = str(
            context.get("edge_id")
            or correlation_edge
            or os.environ.get("NEREIDAGENT_EDGE_ID", "edge-local")
        )
        mission_id = str(context.get("mission_id") or "")
        step_id = str(context.get("step_id") or "")
        job_id = str(context.get("job_id") or "")
        manifests: list[dict[str, Any]] = []
        for index, output in enumerate(outputs):
            if not isinstance(output, MediaProduced):
                raise MediaCapabilityError(
                    "media_producer_failed",
                    "media producer must return MediaProduced records",
                )
            alias = output.alias or str(params.get("artifact_alias") or "")
            artifact_id = _stable_artifact_id(
                alias=alias,
                capability=capability,
                tenant_id=tenant_id,
                device_id=device_id,
                mission_id=mission_id,
                step_id=step_id,
                index=index,
                name=output.name,
            )
            idempotency_key = (
                f"media:{tenant_id}:{mission_id}:{step_id}:{capability}:"
                f"{index}:{output.name}:{alias}"
            )
            audit_context = {
                **context,
                "tenant_id": tenant_id,
                "session_id": correlation.get("session_id", ""),
                "run_id": correlation.get("run_id", ""),
                "work_request_id": correlation.get("work_request_id", ""),
                "work_set_id": correlation.get("work_set_id", ""),
                "job_id": job_id,
                "mission_id": mission_id,
                "plan_id": correlation.get("plan_id", ""),
                "step_id": step_id,
                "device_id": device_id,
                "tool": capability,
                "capability": capability,
                "risk": spec.risk,
                "catalog_version": MEDIA_CATALOG_COORDINATE,
                "result": "media_artifact_stored",
                "producer": getattr(producer, "name", ""),
            }
            manifest = self.artifact_store.store_bytes(
                output.content,
                tenant_id=tenant_id,
                device_id=device_id,
                edge_id=edge_id,
                kind=output.kind,
                content_type=output.content_type,
                artifact_id=artifact_id,
                idempotency_key=idempotency_key,
                correlation=correlation,
                mission_id=mission_id,
                job_id=job_id,
                step_id=step_id,
                retention_class=output.retention_class,
                audit_context=audit_context,
            )
            manifests.append(manifest)

        refs = [artifact_ref_from_manifest(m) for m in manifests]
        producer_meta = {
            "producer": str(getattr(producer, "name", "")),
            "synthetic": bool(getattr(producer, "synthetic", False)),
        }
        if capability == "artifact.collect_logs":
            return {
                "artifacts": manifests,
                "artifact_refs": refs,
                **producer_meta,
            }
        primary = manifests[0]
        return {
            "artifact_id": primary["artifact_id"],
            "sha256": primary["sha256"],
            "content_type": primary["content_type"],
            "artifact_refs": refs,
            **producer_meta,
        }


def _artifact_correlation(context: dict[str, Any]) -> dict[str, Any]:
    correlation: dict[str, Any] = {}
    for key in (
        "session_id",
        "run_id",
        "work_request_id",
        "work_set_id",
        "job_id",
        "mission_id",
        "plan_id",
        "step_id",
    ):
        value = context.get(key)
        if value:
            correlation[key] = str(value)
    return correlation


def _stable_artifact_id(
    *,
    alias: str,
    capability: str,
    tenant_id: str,
    device_id: str,
    mission_id: str,
    step_id: str,
    index: int,
    name: str,
) -> str:
    if alias:
        if not _ARTIFACT_ID_RE.fullmatch(alias) or ".." in alias:
            raise MediaCapabilityError(
                "invalid_artifact_alias",
                "artifact_alias must be 1-128 safe path characters without '..'",
            )
        ArtifactSpool.validate_artifact_id(alias)
    digest = hashlib.sha256(
        canonical_json(
            {
                "alias": alias,
                "capability": capability,
                "tenant_id": tenant_id,
                "device_id": device_id,
                "mission_id": mission_id,
                "step_id": step_id,
                "index": index,
                "name": name,
            }
        ).encode("utf-8")
    ).hexdigest()[:16]
    if alias:
        base = alias[:100].rstrip("._-") or "artifact"
    else:
        base = capability.replace(".", "-")
    candidate = f"{base}-{digest}"
    if len(candidate) > 128:
        candidate = f"art-{digest}"
    return candidate


class DeterministicLocalMediaProducer:
    """Synthetic local producer for tests/offline demos, never hardware evidence.

    Output bytes are deterministic for the same capability/params/context and
    carry an explicit synthetic marker. Results and docs label ``synthetic``;
    do not treat these artifacts as real camera/microphone/device evidence.
    """

    name = "deterministic-local"
    synthetic = True

    def supports(self, capability: str) -> bool:
        return capability in MEDIA_CAPABILITIES

    def produce(
        self, capability: str, params: dict[str, Any], context: dict[str, Any]
    ) -> MediaProduced | list[MediaProduced]:
        identity = canonical_json(
            {
                "capability": capability,
                "params": params,
                "device_id": str(context.get("device_id") or ""),
                "mission_id": str(context.get("mission_id") or ""),
                "step_id": str(context.get("step_id") or ""),
                "producer": self.name,
                "synthetic": True,
            }
        ).encode("utf-8")
        digest = hashlib.sha256(identity).hexdigest()

        if capability == "media.capture_still":
            fmt = str(params.get("format") or "jpeg")
            if fmt == "png":
                return MediaProduced(
                    content=_synthetic_png(digest),
                    kind="image",
                    content_type="image/png",
                )
            return MediaProduced(
                content=_synthetic_jpeg(digest),
                kind="image",
                content_type="image/jpeg",
            )

        if capability == "media.record_clip":
            payload = canonical_json(
                {
                    "producer": self.name,
                    "synthetic": True,
                    "capability": capability,
                    "params": params,
                    "identity_sha256": digest,
                }
            ).encode("utf-8")
            return MediaProduced(
                content=payload,
                kind="video",
                content_type="video/x-nereidagent-synthetic",
            )

        if capability == "artifact.collect_logs":
            types = list(params.get("types") or ["agent"])
            outputs: list[MediaProduced] = []
            for log_type in types:
                content = (
                    "NEREIDAGENT SYNTHETIC LOCAL LOG PRODUCER\n"
                    f"service=nereidagent\ntype={log_type}\n"
                    f"since={params.get('since', '')}\n"
                    f"identity_sha256={digest}\n"
                ).encode("utf-8")
                outputs.append(
                    MediaProduced(
                        content=content,
                        kind="log",
                        content_type="text/plain; charset=utf-8",
                        name=str(log_type),
                    )
                )
            return outputs

        raise MediaCapabilityError(
            "unknown_capability", f"unknown media capability {capability!r}"
        )


def _synthetic_png(digest: str) -> bytes:
    """A valid 1x1 PNG with an explicit synthetic Comment text chunk."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return (
            struct.pack(">I", len(data))
            + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    signature = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)
    raw_scanline = b"\x00\x80"
    comment = f"Comment\x00nereidagent synthetic-local {digest}".encode("ascii")
    return (
        signature
        + chunk(b"IHDR", ihdr)
        + chunk(b"tEXt", comment)
        + chunk(b"IDAT", zlib.compress(raw_scanline))
        + chunk(b"IEND", b"")
    )


def _synthetic_jpeg(digest: str) -> bytes:
    """Minimal synthetic JPEG marker stream with an explicit COM marker."""
    comment = f"nereidagent synthetic-local {digest}".encode("ascii")
    return b"\xff\xd8\xff\xfe" + struct.pack(">H", len(comment) + 2) + comment + b"\xff\xd9"
