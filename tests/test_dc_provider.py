# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
import pytest

from nereid_agent.confirm import Manager
from nereid_agent.tools import DcProvider


class FakeBackend:
    def __init__(self):
        self.discovered = []
        self.invoked = []

    def discover(self, selector, **kwargs):
        self.discovered.append(selector)
        return {"results": [{"device_id": "robot-001", "function": "move"}]}

    def invoke(self, selector, params=None, **kwargs):
        self.invoked.append((selector, params))
        return {"success": True, "result": {"ok": True}}


def test_list_devices_builds_selector():
    backend = FakeBackend()
    provider = DcProvider(backend, Manager())
    provider.call("list_devices", {"device_type": "robot", "location": "lab"})
    assert backend.discovered == ["device(category:robot,location:lab)"]


def test_write_requires_confirmation_token():
    backend = FakeBackend()
    confirm = Manager()
    provider = DcProvider(backend, confirm)
    result = provider.call(
        "invoke_device",
        {"device_id": "robot-001", "function": "move", "args": {"value": 1}},
    )
    assert result["confirmation_required"] is True
    assert backend.invoked == []
    provider.call(
        "invoke_device",
        {
            "device_id": "robot-001",
            "function": "move",
            "args": {"value": 1},
            "confirm_token": result["confirm_token"],
        },
    )
    assert backend.invoked[0][0] == "device(robot-001).function(move)"


def test_invoke_always_requires_confirmation():
    # invoke_device is never read_only per the meta-tool catalogue,
    # even for read-shaped functions like get_reading.
    backend = FakeBackend()
    provider = DcProvider(backend, Manager())
    result = provider.call(
        "invoke_device",
        {"device_id": "sensor-001", "function": "get_reading", "args": {}},
    )
    assert result["confirmation_required"] is True
    assert backend.invoked == []


def test_unknown_tool():
    with pytest.raises(ValueError):
        DcProvider(FakeBackend(), Manager()).call("nope", {})


def test_emergency_stop_bypasses_confirmation():
    backend = FakeBackend()
    provider = DcProvider(backend, Manager())
    provider.call(
        "invoke_device",
        {
            "device_id": "robot-001",
            "function": "emergency_stop",
            "args": {},
            "_skip_confirmation": True,
        },
    )
    assert len(backend.invoked) == 1


def test_invalid_confirm_token_rejected():
    backend = FakeBackend()
    provider = DcProvider(backend, Manager())
    with pytest.raises(ValueError, match="invalid or expired"):
        provider.call(
            "invoke_device",
            {
                "device_id": "robot-001",
                "function": "move",
                "args": {},
                "confirm_token": "deadbeef",
            },
        )
