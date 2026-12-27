# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Durable outgoing event/audit outbox and local Artifact v1 handoff.

This package implements the Agent-local durable half of contract sections 8-10:
ordered ``nereid.event/v1`` records, dual-written audit-v2 records, and the
filesystem Artifact v1 spool/manifest store. No real Link/Edge network client
ships here; callers can invoke :meth:`EventOutboxStore.replay_pending` and
:meth:`ArtifactStore.dispatch_pending_artifacts` explicitly, or inject a
transport/uploader and explicitly start the stoppable :class:`OutboxDispatcher`.
"""
from __future__ import annotations

from .artifacts import (
    ArtifactConflict,
    ArtifactRetentionPolicy,
    ArtifactSpool,
    ArtifactStore,
    ArtifactUploadError,
    LocalSpoolUploader,
    artifact_ref_from_manifest,
    sanitize_error_text,
)
from .dispatcher import OutboxDispatcher
from .events import (
    EVENT_VERSION,
    EVENT_TYPES,
    EventConflict,
    EventOutboxStore,
    OutboxError,
    canonical_event_json,
    normalize_agent_event,
)

__all__ = [
    "EVENT_VERSION",
    "EVENT_TYPES",
    "ArtifactConflict",
    "ArtifactRetentionPolicy",
    "ArtifactSpool",
    "ArtifactStore",
    "ArtifactUploadError",
    "EventConflict",
    "EventOutboxStore",
    "LocalSpoolUploader",
    "OutboxDispatcher",
    "OutboxError",
    "artifact_ref_from_manifest",
    "canonical_event_json",
    "normalize_agent_event",
    "sanitize_error_text",
]
