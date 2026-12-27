# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Durable intake, deterministic runner, retry/policy/budget/cancel/recovery."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from mission_support import (
    FakeExecutor,
    RecordingSleeper,
    make_mission,
    make_step,
    migrated_store,
)

from nereid_agent.confirm import Manager
from nereid_agent.missions import states
from nereid_agent.missions.errors import MissionNotFound, MissionStateError
from nereid_agent.missions.runner import MissionRunner
from nereid_agent.missions.service import MissionService

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "capabilities"


def _service(tmp_path, executor=None, provider=None, sleeper=None, run_immediately=True):
    store = migrated_store(tmp_path)
    service = MissionService(
        store,
        executor=executor,
        provider=provider,
        sleeper=sleeper,
        run_immediately=run_immediately,
    )
    return service, store


def test_persist_exact_bytes_and_hash_before_execution(tmp_path):
    store = migrated_store(tmp_path)
    captured = {}

    class InspectingExecutor(FakeExecutor):
        def execute(self, step, context):
            row = store.get_mission("mission-test-001")
            captured["state_when_running"] = row["state"]
            captured["bytes"] = row["canonical_bytes"]
            captured["hash"] = row["canonical_hash"]
            return super().execute(step, context)

    service = MissionService(store, executor=InspectingExecutor())
    raw = make_mission()
    snapshot = service.intake(raw)

    assert snapshot["state"] == states.COMPLETED
    row = store.get_mission("mission-test-001")
    # Exact canonical accepted package bytes + 64-hex mission_hash persisted.
    assert json.loads(row["canonical_bytes"].decode("utf-8"))["mission_id"] == "mission-test-001"
    assert row["canonical_hash"] == captured["hash"]
    assert len(row["canonical_hash"]) == 64
    assert captured["state_when_running"] == states.STARTED
    assert row["state"] == states.COMPLETED
    # Accepted/persisted/started/completed events all present in order.
    types = [e["event_type"] for e in store.list_events("mission-test-001")]
    assert types[:3] == ["received", "accepted", "persisted"]
    assert "started" in types and "completed" in types


def test_successful_multi_step_mission_records_attempts(tmp_path):
    executor = FakeExecutor({"status.battery": {"soc": 80}, "navigation.status": {"state": "idle"}})
    service, store = _service(tmp_path, executor=executor)
    mission = make_mission(
        steps=[
            make_step("s1", "status.battery"),
            make_step("s2", "navigation.status"),
        ]
    )
    snapshot = service.intake(mission)
    assert snapshot["state"] == states.COMPLETED
    assert [c["step"]["step_id"] for c in executor.calls] == ["s1", "s2"]
    for step in store.list_steps("mission-test-001"):
        assert step["state"] == states.STEP_SUCCEEDED
        assert len(store.list_attempts("mission-test-001", step["step_id"])) == 1


def test_retry_then_success_with_injected_sleeper(tmp_path):
    sleeper = RecordingSleeper()
    # Two failures then success: max_attempts=2 retries => 3 total attempts.
    executor = FakeExecutor(
        [RuntimeError("transient-1"), RuntimeError("transient-2"), {"ok": True}]
    )
    service, store = _service(tmp_path, executor=executor, sleeper=sleeper)
    mission = make_mission(
        steps=[
            make_step(
                "s1",
                "status.battery",
                retry={"max_attempts": 2, "backoff_s": 0.25},
            )
        ]
    )
    snapshot = service.intake(mission)
    assert snapshot["state"] == states.COMPLETED
    assert len(executor.calls) == 3
    assert sleeper.seconds == [0.25, 0.25]
    attempts = store.list_attempts("mission-test-001", "s1")
    assert [a["state"] for a in attempts] == ["failed", "failed", "succeeded"]
    assert store.list_steps("mission-test-001")[0]["attempts"] == 3


def test_retry_exhausted_safe_pauses_by_default(tmp_path):
    executor = FakeExecutor(RuntimeError("device-unreachable"))
    service, store = _service(tmp_path, executor=executor)
    mission = make_mission(
        steps=[
            make_step(
                "s1",
                "status.battery",
                on_failure="safe_pause",
                retry={"max_attempts": 1, "backoff_s": 0},
            )
        ]
    )
    snapshot = service.intake(mission)
    assert snapshot["state"] == states.SAFETY_PAUSED
    row = store.get_mission("mission-test-001")
    assert row["pause_reason"].startswith("step_failed:s1")
    assert row["last_error_code"] == "step_failed"
    types = [e["event_type"] for e in store.list_events("mission-test-001")]
    assert "step_failed" in types and "safety_paused" in types
    assert len(store.list_attempts("mission-test-001", "s1")) == 2


def test_abort_policy_fails_mission(tmp_path):
    executor = FakeExecutor(RuntimeError("boom"))
    service, _ = _service(tmp_path, executor=executor)
    mission = make_mission(
        policy={
            "offline_execution": True,
            "on_step_failure": "abort",
            "retry": {"max_attempts": 0, "backoff_s": 0},
            "allow_skip": False,
        },
        steps=[make_step("s1", "status.battery", on_failure="abort")],
    )
    snapshot = service.intake(mission)
    assert snapshot["state"] == states.FAILED


def test_continue_policy_yields_partial_mission(tmp_path):
    def behavior(step, context):
        if step["step_id"] == "bad":
            raise RuntimeError("nope")
        return {"ok": True}

    service, store = _service(tmp_path, executor=FakeExecutor(behavior))
    mission = make_mission(
        steps=[
            make_step("bad", "status.battery", on_failure="continue"),
            make_step("good", "navigation.status"),
        ]
    )
    snapshot = service.intake(mission)
    assert snapshot["state"] == states.PARTIAL
    by_id = {s["step_id"]: s["state"] for s in store.list_steps("mission-test-001")}
    assert by_id == {"bad": "failed", "good": "succeeded"}


def test_allow_skip_marks_failed_safe_pause_step_skipped(tmp_path):
    executor = FakeExecutor(RuntimeError("missing-media"))
    service, store = _service(tmp_path, executor=executor)
    mission = make_mission(
        policy={
            "offline_execution": True,
            "on_step_failure": "safe_pause",
            "retry": {"max_attempts": 0, "backoff_s": 0},
            "allow_skip": True,
        },
        steps=[make_step("opt", "status.battery", on_failure="safe_pause")],
    )
    snapshot = service.intake(mission)
    assert snapshot["state"] == states.PARTIAL
    step = store.get_step("mission-test-001", "opt")
    assert step["state"] == states.STEP_SKIPPED
    assert any(e["event_type"] == "skipped" for e in store.list_events("mission-test-001"))


def test_budget_exhaustion_halts_before_next_call(tmp_path):
    executor = FakeExecutor()
    service, store = _service(tmp_path, executor=executor)
    mission = make_mission(
        budget={"max_capability_calls": 1, "max_duration_s": 600},
        steps=[
            make_step("s1", "status.battery"),
            make_step("s2", "navigation.status"),
        ],
    )
    snapshot = service.intake(mission)
    assert snapshot["state"] == states.SAFETY_PAUSED
    assert store.get_mission("mission-test-001")["pause_reason"] == "budget_exhausted"
    assert len(executor.calls) == 1
    assert store.get_mission("mission-test-001")["calls_used"] == 1


def test_budget_exhaustion_with_abort_policy_fails(tmp_path):
    executor = FakeExecutor()
    service, _ = _service(tmp_path, executor=executor)
    mission = make_mission(
        budget={"max_capability_calls": 1, "max_duration_s": 600},
        policy={
            "offline_execution": True,
            "on_step_failure": "abort",
            "retry": {"max_attempts": 0, "backoff_s": 0},
            "allow_skip": False,
        },
        steps=[make_step("s1", "status.battery"), make_step("s2", "navigation.status")],
    )
    assert service.intake(mission)["state"] == states.FAILED


def test_cancel_before_run_is_cooperative_and_skips_executor(tmp_path):
    executor = FakeExecutor()
    service, store = _service(tmp_path, executor=executor, run_immediately=False)
    service.intake(make_mission(), run=False)
    canceled = service.cancel("mission-test-001", reason="operator-stop")
    assert canceled["state"] == states.CANCELED
    assert store.get_mission("mission-test-001")["cancel_requested"] is True
    # Running a terminal/canceled Mission is a no-op snapshot.
    service.run_mission("mission-test-001")
    assert executor.calls == []


class FakeProviderForCancel:
    def __init__(self):
        self.calls = []

    def call(self, name, args, context=None):
        self.calls.append((name, args, context))
        return {"ok": True}


def test_cancel_attempts_best_effort_nav_cancel_and_stop_with_grant(tmp_path):
    provider = FakeProviderForCancel()
    service, store = _service(tmp_path, provider=provider, run_immediately=False)
    mission = make_mission(
        steps=[
            make_step(
                "goal",
                "navigation.goal",
                risk="write",
                params={"x_m": 1.0, "y_m": 2.0, "goal_id": "goal-7"},
            )
        ]
    )
    service.intake(mission, run=False)
    service.cancel("mission-test-001")

    functions = [args["function"] for _, args, _ in provider.calls]
    assert "navigation.cancel" in functions and "locomotion.stop" in functions
    cancel_call = next(c for c in provider.calls if c[1]["function"] == "navigation.cancel")
    assert cancel_call[1]["args"]["goal_id"] == "goal-7"
    # Compensation runs under the server-verified Mission grant context.
    ctx = cancel_call[2]
    assert ctx["mission_grant_verified"] is True
    assert ctx["grant_id"] == "grant-test-001"
    assert ctx["mission_version"] == "mission/v1"


def test_cancel_does_not_block_behind_running_executor(tmp_path):
    """Regression: cancel control plane must bypass the runner-held store lock.

    A worker thread runs a two-step Mission whose first executor call blocks
    on a test Event. The main thread cancels and must return promptly via the
    in-process event + an independent SQLite control connection; only after
    releasing the first call does the runner observe cancellation, skip the
    later step and finalize with best-effort compensation.
    """
    entered = threading.Event()
    release = threading.Event()

    class BlockingExecutor:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def execute(self, step, context):  # noqa: ANN001
            self.calls.append(step["step_id"])
            entered.set()
            assert release.wait(timeout=10), "blocking executor was not released"
            return {"ok": True}

    provider = FakeProviderForCancel()
    executor = BlockingExecutor()
    service, store = _service(tmp_path, executor=executor, provider=provider)
    mission = make_mission(
        steps=[
            make_step(
                "s1-goal",
                "navigation.goal",
                risk="write",
                params={"x_m": 1.0, "y_m": 2.0, "goal_id": "goal-block-1"},
            ),
            make_step("s2-status", "navigation.status"),
        ]
    )

    worker = threading.Thread(
        target=service.intake, args=(mission,), kwargs={"run": True}, daemon=True
    )
    worker.start()
    assert entered.wait(timeout=5), "runner never entered the first executor call"

    # Unknown ids must still 404 promptly through the independent control
    # connection while the runner lock is held by the worker.
    with pytest.raises(MissionNotFound):
        service.cancel("mission-does-not-exist")

    started = time.monotonic()
    response = service.cancel("mission-test-001", reason="prompt-operator-cancel")
    elapsed = time.monotonic() - started
    # If cancel wrongly took the runner-held main lock it would block here
    # until release.set() below (up to the 10s executor timeout).
    assert elapsed < 2.0, f"cancel blocked for {elapsed:.2f}s behind the runner"
    assert response["cancel_requested"] is True
    assert response["active_runner"] is True
    assert response["state"] == states.STARTED

    release.set()
    worker.join(timeout=10)
    assert not worker.is_alive(), "runner thread did not finish after cancel"

    final = service.status("mission-test-001")
    assert final["state"] == states.CANCELED
    # The first (in-flight) step ran; the second ordered step never executed.
    assert executor.calls == ["s1-goal"]
    step_states = {s["step_id"]: s["state"] for s in final["steps"]}
    assert step_states["s1-goal"] == states.STEP_SUCCEEDED
    assert step_states["s2-status"] == states.STEP_PENDING

    # The runner performed compensation itself after the blocked call returned.
    functions = [args["function"] for _, args, _ in provider.calls]
    assert "navigation.cancel" in functions
    assert "locomotion.stop" in functions
    cancel_call = next(
        c for c in provider.calls if c[1]["function"] == "navigation.cancel"
    )
    assert cancel_call[1]["args"]["goal_id"] == "goal-block-1"
    assert cancel_call[2]["mission_grant_verified"] is True

    events = [e["event_type"] for e in store.list_events("mission-test-001")]
    assert "cancel_requested" in events and "canceled" in events


def test_cancel_interrupts_retry_backoff_via_event(tmp_path):
    """Default real sleeper is event-interruptible; cancel wakes backoff."""
    import sqlite3

    first_attempt = threading.Event()

    def flaky(step, context):  # noqa: ANN001
        first_attempt.set()
        raise RuntimeError("transient-device-failure")

    # No injected sleeper -> MissionRunner uses the event-interruptible wait.
    service, store = _service(tmp_path, executor=FakeExecutor(flaky))
    mission = make_mission(
        steps=[
            make_step(
                "s1",
                "status.battery",
                retry={"max_attempts": 2, "backoff_s": 30.0},
                on_failure="abort",
            )
        ]
    )
    worker = threading.Thread(target=service.intake, args=(mission,), daemon=True)
    worker.start()
    assert first_attempt.wait(timeout=5)

    # Wait (via an independent read connection) until the failed attempt is
    # recorded and the step enters "retrying", i.e. the runner is at/inside
    # the 30s interruptible backoff. This keeps the single-attempt assertion
    # deterministic without touching the runner-held store lock.
    db_path = store.db_path
    deadline = time.monotonic() + 5
    entered_backoff = False
    while time.monotonic() < deadline:
        conn = sqlite3.connect(db_path)
        try:
            row = conn.execute(
                "SELECT state FROM mission_steps WHERE mission_id=? AND step_id=?",
                ("mission-test-001", "s1"),
            ).fetchone()
        finally:
            conn.close()
        if row and row[0] == states.STEP_RETRYING:
            entered_backoff = True
            break
        time.sleep(0.01)
    assert entered_backoff, "runner never entered the retrying/backoff state"

    started = time.monotonic()
    response = service.cancel("mission-test-001")
    assert response["cancel_requested"] is True
    worker.join(timeout=5)
    elapsed = time.monotonic() - started
    assert not worker.is_alive(), "runner did not wake from backoff after cancel"
    assert elapsed < 4.0

    final = service.status("mission-test-001")
    assert final["state"] == states.CANCELED
    # Only the first attempt ran before cancellation; no real 30s sleep.
    attempts = store.list_attempts("mission-test-001", "s1")
    assert len(attempts) == 1


def test_media_catalog_step_fails_closed_without_media_adapter(tmp_path):
    """Known media capability passes validation; execution fails closed."""
    provider = FakeProviderForCancel()
    # executor=None with a provider builds the real ProviderStepExecutor and an
    # empty media producer registry (fail closed, no fabricated capture).
    service, store = _service(tmp_path, provider=provider)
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
    assert len(attempts) == 1
    assert attempts[0]["state"] == "failed"
    assert attempts[0]["error_code"] == "media_adapter_unavailable"
    # Fail closed before any provider/device call.
    assert provider.calls == []


def test_recover_interrupted_pauses_started_but_keeps_accepted_runnable(tmp_path):
    executor = FakeExecutor()
    service, store = _service(tmp_path, executor=executor, run_immediately=False)

    # accepted Mission A (never started)
    service.intake(make_mission(mission_id="mission-a"), run=False)
    # started Mission B with a stale in-flight state
    service.intake(make_mission(mission_id="mission-b"), run=False)
    store.update_state("mission-b", states.STARTED, mark_started=True)

    result = service.recover_interrupted()
    assert result["paused"] == ["mission-b"]
    assert result["runnable"] == ["mission-a"]
    row_b = store.get_mission("mission-b")
    assert row_b["state"] == states.SAFETY_PAUSED
    assert row_b["pause_reason"] == states.RECOVERY_REASON
    assert any(
        e["event_type"] == "recovery_paused"
        for e in store.list_events("mission-b")
    )

    # Explicit run of the accepted Mission works; the paused one is not
    # auto-resumed (conservative recovery).
    snapshot = service.run_mission("mission-a")
    assert snapshot["state"] == states.COMPLETED
    assert store.get_mission("mission-b")["state"] == states.SAFETY_PAUSED


def test_status_and_cancel_body_require_mission_id(tmp_path):
    service, _ = _service(tmp_path, executor=FakeExecutor())
    with pytest.raises(MissionStateError):
        service.handle_status_body({})
    with pytest.raises(MissionStateError):
        service.handle_cancel_body({})


def test_grant_bridge_runs_real_provider_write_without_interactive_token(tmp_path):
    """End-to-end bridge: Mission grant -> DcProvider write -> fake backend."""
    from nereid_agent.capabilities import load_registry
    from nereid_agent.sage import Verdict
    from nereid_agent.tools import DcProvider

    class AllowSage:
        def evaluate(self, payload):
            return Verdict(result="allow", decision_id="sage-mission", version=2)

    class BrandBackend:
        def __init__(self):
            self.invokes = []

        def discover(self, selector, **kwargs):
            return {
                "results": [
                    {
                        "device_id": "dog-1",
                        "name": "dog-1",
                        "profileName": "FakeQuadruped-A",
                        "labels": ["brand-a", "quadruped"],
                    }
                ]
            }

        def invoke(self, selector, params=None, **kwargs):
            self.invokes.append((selector, params, kwargs.get("method")))
            return {"ok": True}

    backend = BrandBackend()
    manager = Manager(str(tmp_path / "audit.jsonl"))
    registry = load_registry(FIXTURES)
    provider = DcProvider(backend, manager, AllowSage(), registry=registry)

    store = migrated_store(tmp_path, name="grant.db")
    service = MissionService(store, provider=provider)
    mission = make_mission(
        steps=[
            make_step(
                "move",
                "locomotion.velocity",
                risk="write",
                params={"vx_mps": 0.5, "wz_radps": 0.25},
            )
        ]
    )
    snapshot = service.intake(mission)
    assert snapshot["state"] == states.COMPLETED
    assert len(backend.invokes) == 1
    selector, params, method = backend.invokes[0]
    assert "cmd_vel" in selector and method == "PUT"
    assert params == {"linear_x": 0.5, "linear_y": 0.0, "angular_z": 0.25}

    events = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    write_ok = next(e for e in events if e.get("capability") == "locomotion.velocity" and e.get("result") == "allow")
    assert write_ok["grant_id"] == "grant-test-001"
    assert write_ok["mission_id"] == "mission-test-001"
    assert write_ok["mission_version"] == "mission/v1"
    assert write_ok["step_id"] == "move"
    assert write_ok["token_present"] is True
