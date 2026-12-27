# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Durable outgoing event/audit outbox and local Artifact v1 handoff.

This package implements the Agent-local durable half of contract sections 8-10:
ordered ``nereid.event/v1`` records, dual-written audit-v2 records, and the
filesystem Artifact v1 spool/manifest store. It intentionally has no network
client or background scheduler; callers invoke :meth:`OutboxStore.replay_pending`
and :meth:`ArtifactStore.dispatch_pending_artifacts` explicitly (or inject an
Edge/Link transport/uploader in production).
"""
from __future__ import annotations

from .artifacts import (
    ArtifactConflict,
    ArtifactSpool,
    ArtifactStore,
    ArtifactUploadError,
    LocalSpoolUploader,
)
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
    "ArtifactSpool",
    "ArtifactStore",
    "ArtifactUploadError",
    "EventConflict",
    "EventOutboxStore",
    "LocalSpoolUploader",
    "OutboxError",
    "canonical_event_json",
    "normalize_agent_event",
]
