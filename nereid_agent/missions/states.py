# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Mission/step/event state vocabulary (mission-examples-v1 aligned)."""
from __future__ import annotations

# Mission lifecycle states.
RECEIVED = "received"
REJECTED = "rejected"
ACCEPTED = "accepted"
STARTED = "started"
SAFETY_PAUSED = "safety_paused"
COMPLETED = "completed"
PARTIAL = "partial"
FAILED = "failed"
CANCELED = "canceled"
EXPIRED = "expired"

#: States from which no further automatic progression is possible.
TERMINAL_STATES = frozenset({COMPLETED, PARTIAL, FAILED, CANCELED, EXPIRED, REJECTED})

#: States that represent unfinished persisted work for recovery/status.
UNFINISHED_STATES = frozenset({ACCEPTED, STARTED, SAFETY_PAUSED})

# Step states.
STEP_PENDING = "pending"
STEP_STARTED = "started"
STEP_RETRYING = "retrying"
STEP_SUCCEEDED = "succeeded"
STEP_FAILED = "failed"
STEP_SKIPPED = "skipped"

# Append-only event types recorded in mission_events.
EVENT_RECEIVED = "received"
EVENT_REJECTED = "rejected"
EVENT_ACCEPTED = "accepted"
EVENT_PERSISTED = "persisted"
EVENT_STARTED = "started"
EVENT_STEP_STARTED = "step_started"
EVENT_STEP_SUCCEEDED = "step_succeeded"
EVENT_STEP_FAILED = "step_failed"
EVENT_RETRYING = "retrying"
EVENT_SKIPPED = "skipped"
EVENT_SAFETY_PAUSED = "safety_paused"
EVENT_COMPLETED = "completed"
EVENT_PARTIAL = "partial"
EVENT_FAILED = "failed"
EVENT_CANCELED = "canceled"
EVENT_EXPIRED = "expired"
EVENT_CANCEL_REQUESTED = "cancel_requested"
EVENT_RECOVERY_PAUSED = "recovery_paused"

#: Persisted reason for conservative restart recovery of in-flight work.
RECOVERY_REASON = "restart_recovery_requires_status_reconciliation"
