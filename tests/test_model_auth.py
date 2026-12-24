# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from nereid_agent.model import Client


class _Handler(BaseHTTPRequestHandler):
    captured = {}

    def do_POST(self):  # noqa: N802
        type(self).captured = {
            "path": self.path,
            "headers": dict(self.headers),
            "body": json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)))),
        }
        payload = {"choices": [{"message": {"content": "ok"}}]}
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # noqa: D102
        pass


@pytest.fixture
def fake_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_bearer_auth_sent(fake_server):
    Client(fake_server, "gpt-x", 5, api_key="sk-test").chat([], [])
    assert _Handler.captured["headers"]["Authorization"] == "Bearer sk-test"
    assert _Handler.captured["path"] == "/v1/chat/completions"


def test_custom_header_and_scheme(fake_server):
    Client(
        fake_server,
        "qwen-max",
        5,
        api_key="tok",
        auth_header="X-API-Key",
        auth_scheme="",
    ).chat([], [])
    assert _Handler.captured["headers"]["X-Api-Key"] == "tok"


def test_no_key_sends_no_auth(fake_server):
    Client(fake_server, "model", 5).chat([], [])
    assert "Authorization" not in _Handler.captured["headers"]


def test_base_url_already_ending_in_v1(fake_server):
    Client(fake_server + "/v1", "model", 5).chat([], [])
    assert _Handler.captured["path"] == "/v1/chat/completions"
