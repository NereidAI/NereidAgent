# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from nereid_agent.edgex import EdgexBackend
from nereid_agent.link import MockLinkClient
from nereid_agent.model import Client
from nereid_agent.verify import verify_tool_calling


@pytest.fixture()
def edgex_url():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if "/deviceprofile/name/" in self.path:
                body = {"profile": {"name": "Random-Integer-Device", "model": "Device-Virtual-01"}}
            elif "/device/name/" in self.path:
                body = {"deviceCoreCommand": {"coreCommands": [{"name": "WriteInt16Value"}]}}
            else:
                body = {}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_edgex_profile_and_command(edgex_url):
    backend = EdgexBackend(edgex_url, edgex_url)
    assert backend.profile("Random-Integer-Device")["model"] == "Device-Virtual-01"
    assert backend.command("Random-Integer-Device", "WriteInt16Value")["name"] == "WriteInt16Value"
    assert backend.command("Random-Integer-Device", "Nope") == {}


def test_mock_link_dispatch():
    client = MockLinkClient()
    receipt = client.dispatch({"plan_id": "p1"})
    assert receipt["status"] == "QUEUED"
    assert receipt["plan_id"] == "p1"
    assert len(client.dispatched) == 1


@pytest.fixture()
def model_url():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = {"choices": [{"message": {"role": "assistant", "tool_calls": [{"id": "1", "function": {"name": "list_devices", "arguments": "{}"}}]}}]}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_verify_tool_calling_ok(model_url):
    result = verify_tool_calling(Client(model_url, "model", 5))
    assert result == {"ok": True, "tool": "list_devices"}
