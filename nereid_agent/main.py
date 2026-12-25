# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
"""Entry point: nereid-agent App Service on the Python EdgeX SDK."""
from __future__ import annotations

import asyncio
import os
from typing import Any

from fastapi import HTTPException, Request

from app_functions_sdk_py.factory import new_app_service

from .agent import Loop
from .config import ServiceConfig
from .confirm import Manager
from .model import Client
from .edgex import EdgexBackend
from .link import LinkClient, MockLinkClient
from .plan import execute_plan, validate_plan
from .sage import SageClient
from .verify import verify_tool_calling
from .tools import DcProvider, default_backend

SERVICE_KEY = "nereid-agent"
VERSION = os.getenv("NEREIDAGENT_VERSION", "0.0.0-dev")


def _throttle_busy_watchers() -> None:
    """Work around an SDK busy-spin: KeeperClient.watch_for_changes loops
    on Queue.get_nowait() with no sleep, pinning a CPU core and starving
    the event loop. Sleeping briefly on Empty throttles those watchers
    without changing their semantics (they only react to new messages)."""
    import queue
    import time

    original = queue.Queue.get_nowait

    def get_nowait(self: queue.Queue) -> Any:  # type: ignore[valid-type]
        try:
            return original(self)
        except queue.Empty:
            time.sleep(0.2)
            raise

    queue.Queue.get_nowait = get_nowait  # type: ignore[method-assign]


class App:
    def __init__(self) -> None:
        self.service_key = SERVICE_KEY
        self.service = None
        self.cfg = ServiceConfig()
        self.confirm = Manager(
            os.environ.get("NEREIDAGENT_AUDIT_PATH", "/app/data/audit.jsonl")
        )
        self.loop: Loop | None = None

    def create_and_run(self) -> int:
        _throttle_busy_watchers()
        service, ok = new_app_service(self.service_key)
        if not ok:
            return -1
        self.service = service
        try:
            service.load_custom_config(self.cfg, "NereidAgent")
            self.cfg.normalize()
        except Exception as exc:  # noqa: BLE001
            service.logger().error(f"failed load custom configuration: {exc}")
            return -1

        model = self.cfg.NereidAgent.Model
        if not model.ToolCalling:
            service.logger().warn(
                "model tool_calling is not verified for this deployment"
            )

        try:
            client = Client(
                model.BaseURL,
                model.Model,
                model.TimeoutS,
                api_key=model.ApiKey,
                auth_header=model.AuthHeader,
                auth_scheme=model.AuthScheme,
            )
        except ValueError as exc:
            service.logger().error(f"model endpoint rejected: {exc}")
            return -1
        # Default backend is EdgeX (core-metadata/core-command); the
        # Device Connect mesh is opt-in via NEREIDAGENT_BACKEND=dc.
        if os.environ.get("NEREIDAGENT_BACKEND", "edgex").lower() == "dc":
            backend: Any = default_backend()
        else:
            backend = EdgexBackend(
                os.environ.get(
                    "NEREIDAGENT_EDGE_X_CORE_METADATA_URL",
                    "http://edgex-core-metadata:59881",
                ),
                os.environ.get(
                    "NEREIDAGENT_EDGE_X_CORE_COMMAND_URL",
                    "http://edgex-core-command:59882",
                ),
            )
        provider = DcProvider(
            backend,
            self.confirm,
            SageClient(os.environ.get("NEREIDAGENT_SAGE_URL", "")),
        )
        self.loop = Loop(client, provider, self.confirm, model.MaxSteps)

        async def run_handler(req: Request) -> Any:
            body = await req.json()
            try:
                # Model/tool calls block for tens of seconds; keep the
                # event loop (and ping) responsive by running them in a thread.
                return {"answer": await asyncio.to_thread(self.loop.run, body.get("prompt", ""))}
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=502, detail=str(exc)) from exc

        async def confirm_handler(req: Request) -> Any:
            body = await req.json()
            try:
                return await asyncio.to_thread(
                    provider.call,
                    "invoke_device",
                    {
                        "device_id": body.get("device_id", ""),
                        "function": body.get("function", ""),
                        "args": body.get("args") or {},
                        "confirm_token": body.get("confirm_token", ""),
                    },
                )
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=502, detail=str(exc)) from exc

        async def emergency_stop_handler(req: Request) -> Any:
            # Deterministic stop: never via the LLM. Invoke the
            # emergency_stop function on every device that exposes it.
            self.confirm.audit("emergency-stop requested")
            found = provider.call("get_device_functions", {"device_id": "*"})
            device_ids = [
                r.get("device_id", "")
                for r in (found.get("results") or [])
                if r.get("device_id")
            ] or ["*"]
            for device_id in device_ids:
                try:
                    provider.call(
                        "invoke_device",
                        {
                            "device_id": device_id,
                            "function": "emergency_stop",
                            "args": {},
                            "_skip_confirmation": True,
                        },
                    )
                except Exception:  # noqa: BLE001 - best effort per device
                    self.confirm.audit(f"emergency-stop failed device={device_id}")
            return {"state": "stopped"}

        async def ping_handler(req: Request) -> Any:
            return {"serviceName": SERVICE_KEY, "ok": True}

        async def plan_handler(req: Request) -> Any:
            body = await req.json()
            try:
                return execute_plan(body, provider, self.confirm)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=422, detail=str(exc)) from exc

        async def verify_handler(req: Request) -> Any:
            return verify_tool_calling(client)

        async def dispatch_handler(req: Request) -> Any:
            body = await req.json()
            try:
                validate_plan(body)
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            link_url = os.environ.get("NEREIDAGENT_LINK_URL", "")
            link = LinkClient(link_url) if link_url else MockLinkClient()
            return link.dispatch(body)

        for route, handler in (
            ("/api/v3/agent/ping", ping_handler),
            ("/api/v3/agent/plan", plan_handler),
            ("/api/v3/agent/verify", verify_handler),
            ("/api/v3/agent/dispatch", dispatch_handler),
            ("/api/v3/agent/run", run_handler),
            ("/api/v3/agent/confirm", confirm_handler),
            ("/api/v3/agent/emergency-stop", emergency_stop_handler),
        ):
            try:
                methods = ["GET", "POST"] if route == "/api/v3/agent/ping" else ["POST"]
                service.add_custom_route(route, False, handler, methods=methods)
            except Exception as exc:  # noqa: BLE001
                service.logger().error(f"AddCustomRoute {route} failed: {exc}")
                return -1

        asyncio.run(service.run())
        return 0


def main() -> None:
    os._exit(App().create_and_run())


if __name__ == "__main__":
    main()
