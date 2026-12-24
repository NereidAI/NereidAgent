# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from nereid_agent.edgex import EdgexBackend


@pytest.fixture()
def edgex_url():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/v3/device/all":
                body = {
                    "devices": [
                        {
                            "name": "Random-Integer-Device",
                            "profileName": "Random-Integer-Device",
                            "labels": ["device-virtual-example"],
                            "operatingState": "UP",
                        }
                    ]
                }
            elif "/api/v3/device/name/" in self.path:
                body = {
                    "deviceCoreCommand": {
                        "coreCommands": [{"name": "WriteInt16Value"}]
                    }
                }
            else:
                body = {"value": 42}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_PUT(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')

        def log_message(self, *args):  # noqa: D401
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_discover_devices(edgex_url):
    backend = EdgexBackend(edgex_url, edgex_url)
    result = backend.discover("device(*)")
    assert result["count"] == 1
    assert result["results"][0]["device_id"] == "Random-Integer-Device"


def test_discover_functions(edgex_url):
    backend = EdgexBackend(edgex_url, edgex_url)
    result = backend.discover("device(Random-Integer-Device).function(*)")
    assert result["results"] == [
        {"device_id": "Random-Integer-Device", "function": "WriteInt16Value"}
    ]


def test_invoke_write_uses_put(edgex_url):
    backend = EdgexBackend(edgex_url, edgex_url)
    result = backend.invoke(
        "device(Random-Integer-Device).function(WriteInt16Value)",
        params={"value": 42},
    )
    assert result == {"status": "ok"}
