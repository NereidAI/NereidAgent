# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from nereid_agent.agent import Loop
from nereid_agent.confirm import Manager
from nereid_agent.model import Client
from nereid_agent.tools import DcProvider


class FakeBackend:
    def discover(self, selector, **kwargs):
        return {"results": []}

    def invoke(self, selector, params=None, **kwargs):
        return {"success": True}


class _Handler(BaseHTTPRequestHandler):
    calls = 0

    def do_POST(self):  # noqa: N802
        _ = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        type(self).calls += 1
        if type(self).calls == 1:
            payload = {
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "id": "1",
                                    "function": {
                                        "name": "list_devices",
                                        "arguments": "{}",
                                    },
                                }
                            ]
                        }
                    }
                ]
            }
        else:
            payload = {"choices": [{"message": {"content": "done"}}]}
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # noqa: D102
        pass


@pytest.fixture
def fake_model():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_tool_call_round_trip(fake_model):
    loop = Loop(
        Client(fake_model, "model", 5),
        DcProvider(FakeBackend(), Manager()),
        Manager(),
        max_steps=5,
    )
    assert loop.run("list devices") == "done"


def test_max_steps_exceeded(fake_model):
    _Handler.calls = 0
    loop = Loop(
        Client(fake_model, "model", 5),
        DcProvider(FakeBackend(), Manager()),
        Manager(),
        max_steps=1,
    )
    with pytest.raises(RuntimeError, match="max_steps"):
        loop.run("loop forever")
