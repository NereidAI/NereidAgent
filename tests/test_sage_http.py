# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Fake NereidSage HTTP server: response parsing and stop fail-open policy."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from nereid_agent.capabilities import load_registry
from nereid_agent.confirm import Manager
from nereid_agent.sage import SageClient, SageUnavailable
from nereid_agent.tools import DcProvider

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "capabilities"


class _SageHandler(BaseHTTPRequestHandler):
    mode = "allow"
    last_body = None
    last_path = ""
    last_auth = ""

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        type(self).last_body = json.loads(raw or b"{}")
        type(self).last_path = self.path
        type(self).last_auth = self.headers.get("Authorization", "")
        if type(self).mode == "http500":
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b'{"error":"boom"}')
            return
        bodies = {
            "allow": {"decision_id": "d-edge", "version": 3, "output": {"result": "allow"}},
            "deny": {"decision_id": "d-edge", "version": 3, "result": "deny"},
            "malformed": {"unexpected": True},
        }
        body = bodies[type(self).mode]
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture()
def sage_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SageHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    yield url, _SageHandler
    server.shutdown()
    server.server_close()


def test_sage_allow_wrapped_output(sage_server):
    url, handler = sage_server
    handler.mode = "allow"
    verdict = SageClient(url, "d-edge").evaluate({"capability": "x"})
    assert verdict.result == "allow"
    assert verdict.decision_id == "d-edge"
    assert verdict.version == 3
    assert handler.last_path == "/api/v1/sage/decisions/d-edge/evaluate"
    assert handler.last_body == {
        "input": {"capability": "x"},
        "dry_run": False,
        "trace": False,
    }


def test_sage_deny_top_level_result(sage_server):
    url, handler = sage_server
    handler.mode = "deny"
    verdict = SageClient(url, "d-edge").evaluate({})
    assert verdict.result == "deny"


def test_sage_malformed_response_unavailable(sage_server):
    url, handler = sage_server
    handler.mode = "malformed"
    with pytest.raises(SageUnavailable):
        SageClient(url, "d-edge").evaluate({})


def test_sage_http_500_unavailable(sage_server):
    url, handler = sage_server
    handler.mode = "http500"
    with pytest.raises(SageUnavailable):
        SageClient(url, "d-edge").evaluate({})


def test_sage_connection_refused_unavailable():
    with pytest.raises(SageUnavailable):
        SageClient("http://127.0.0.1:1", "d-edge", timeout=1).evaluate({})


def test_sage_missing_decision_id_fails_closed(sage_server):
    url, _ = sage_server
    with pytest.raises(SageUnavailable, match="decision id"):
        SageClient(url, "").evaluate({})


def test_sage_bearer_token_sent_in_header(sage_server):
    url, handler = sage_server
    handler.mode = "allow"
    client = SageClient(url, "d-edge", token="secret-test-token")
    verdict = client.evaluate({"capability": "x"})
    assert verdict.result == "allow"
    assert handler.last_auth == "Bearer secret-test-token"


class _StopBackend:
    def __init__(self):
        self.calls = []
        self.devices = [
            {"device_id": "dog-1", "profileName": "FakeQuadruped-A", "labels": ["brand-a", "quadruped"]}
        ]

    def discover(self, selector, **kwargs):
        return {"results": self.devices}

    def invoke(self, selector, params=None, **kwargs):
        self.calls.append((selector, params, kwargs.get("method")))
        return {"ok": True}


def test_soft_stop_permitted_when_sage_http_unavailable(sage_server, tmp_path):
    url, handler = sage_server
    handler.mode = "http500"
    backend = _StopBackend()
    manager = Manager(str(tmp_path / "audit.jsonl"))
    provider = DcProvider(
        backend,
        manager,
        SageClient(url, "d-edge"),
        registry=load_registry(FIXTURES),
    )
    result = provider.call(
        "invoke_device",
        {"device_id": "dog-1", "function": "locomotion.stop", "args": {}},
    )
    assert result == {"ok": True}
    assert backend.calls == [
        ("device(dog-1).function(stop_motion)", {"stop": True}, "PUT")
    ]
    events = [json.loads(line) for line in manager.audit_log()]
    assert any(e.get("result") == "sage_unavailable_permit_stop" for e in events)
