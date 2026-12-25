# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
import pytest

from nereid_agent.confirm import Manager
from nereid_agent.model import Client, is_local_endpoint
from nereid_agent.sage import SageClient, SageUnavailable
from nereid_agent.tools import DcProvider


class FakeBackend:
    def discover(self, selector, **kwargs):
        return {"results": [], "count": 0}

    def invoke(self, selector, params=None, **kwargs):
        return {"ok": True}


def test_local_endpoint_detection():
    assert is_local_endpoint("http://localhost:8000/v1")
    assert is_local_endpoint("http://127.0.0.1:8000")
    assert is_local_endpoint("http://192.168.1.10:8000")
    assert not is_local_endpoint("https://api.openai.com/v1")
    assert not is_local_endpoint("http://m-xxx.inference.example.org")


def test_client_rejects_cloud_endpoint():
    with pytest.raises(ValueError, match="forbidden"):
        Client("https://api.openai.com/v1", "model", 5)


def test_sage_unconfigured_blocks_write():
    confirm = Manager()
    token = confirm.issue("d1", "move")
    provider = DcProvider(FakeBackend(), confirm, SageClient(""))
    with pytest.raises(RuntimeError, match="sage re-evaluation unavailable"):
        provider.call(
            "invoke_device",
            {
                "device_id": "d1",
                "function": "move",
                "args": {},
                "confirm_token": token,
            },
        )


def test_audit_event_records_parity_fields():
    manager = Manager()
    manager.audit_event(
        plan_id="p1",
        decision_id="d1",
        decision_version=2,
        device_id="d1",
        token_present=True,
        result="allow",
    )
    entry = manager.audit_log()[-1]
    assert '"plan_id": "p1"' in entry
    assert '"token_present": true' in entry
