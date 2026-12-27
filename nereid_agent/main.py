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
from .capabilities import AdapterConfigError, load_registry
from .config import ServiceConfig
from .confirm import Manager
from .model import Client
from .edgex import EdgexBackend
from .link import LinkClient, MockLinkClient
from .outbox import ArtifactStore
from .media import (
    DeterministicLocalMediaProducer,
    MediaExecutor,
    MediaProducerRegistry,
)
from .missions import (
    DeliveryHandler,
    EdgeTokenAuthenticator,
    MissionError,
    MissionService,
    MissionStore,
)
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
        self.artifact_store: ArtifactStore | None = None
        self.media_executor: MediaExecutor | None = None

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
        capabilities_dir = os.environ.get(
            "NEREIDAGENT_CAPABILITIES_DIR", "res/capabilities"
        )
        try:
            registry = load_registry(capabilities_dir)
        except AdapterConfigError as exc:
            service.logger().error(f"invalid capability adapter configuration: {exc}")
            return -1
        if registry.adapters:
            service.logger().info(
                f"loaded {len(registry.adapters)} capability adapter(s) from {capabilities_dir}"
            )

        sage = SageClient(
            os.environ.get("NEREIDAGENT_SAGE_URL", ""),
            decision_id=os.environ.get("NEREIDAGENT_SAGE_DECISION_ID", ""),
            token=os.environ.get("NEREIDAGENT_SAGE_TOKEN", ""),
        )
        provider = DcProvider(backend, self.confirm, sage, registry=registry)
        self.loop = Loop(client, provider, self.confirm, model.MaxSteps)

        # Durable Mission/delivery slice. The database is never auto-migrated
        # from route startup: a missing/old schema disables only the Mission
        # routes with a clear 503 and an operator migration command, while all
        # pre-existing routes stay intact.
        mission_handler: DeliveryHandler | None = None
        mission_service: MissionService | None = None
        mission_db = os.environ.get("NEREIDAGENT_MISSION_DB", "/app/data/missions.db")
        artifact_spool = os.environ.get(
            "NEREIDAGENT_ARTIFACT_SPOOL", "/app/data/artifacts"
        )
        edge_auth = EdgeTokenAuthenticator.from_env()
        try:
            mission_store = MissionStore.open(mission_db)
            # Outbox/audit/artifact local durable half. This only wires explicit
            # replay/dispatch seams; no background thread or network client starts.
            self.confirm.set_audit_sink(
                mission_store.outbox.insert_audit_record
            )
            self.artifact_store = ArtifactStore(
                mission_store.conn,
                artifact_spool,
                lock=mission_store.lock,
                outbox=mission_store.outbox,
                auditor=self.confirm,
            )
            media_producer_name = os.environ.get(
                "NEREIDAGENT_MEDIA_PRODUCER", ""
            ).strip().lower()
            media_producers = MediaProducerRegistry()
            if media_producer_name:
                if media_producer_name != "local-deterministic":
                    service.logger().error(
                        "unsupported NEREIDAGENT_MEDIA_PRODUCER value; only "
                        "'local-deterministic' is shipped for synthetic local tests"
                    )
                    return -1
                devices = [
                    item.strip()
                    for item in os.environ.get(
                        "NEREIDAGENT_LOCAL_MEDIA_DEVICES", ""
                    ).split(",")
                    if item.strip()
                ]
                local_producer = DeterministicLocalMediaProducer()
                for device_id in dict.fromkeys(devices):
                    media_producers.register(device_id, local_producer)
                if devices:
                    service.logger().warn(
                        "synthetic deterministic local media producer enabled for "
                        f"explicit device(s): {', '.join(dict.fromkeys(devices))}; "
                        "outputs are marked synthetic and are not hardware evidence"
                    )
                else:
                    service.logger().warn(
                        "NEREIDAGENT_MEDIA_PRODUCER=local-deterministic set but "
                        "NEREIDAGENT_LOCAL_MEDIA_DEVICES is empty; media execution "
                        "remains fail-closed"
                    )
            self.media_executor = MediaExecutor(self.artifact_store, media_producers)
            mission_service = MissionService(
                mission_store,
                provider=provider,
                media_executor=self.media_executor,
            )
            mission_service.artifact_store = self.artifact_store
            mission_handler = DeliveryHandler(
                mission_service,
                authenticator=edge_auth,
                confirm=self.confirm,
                plan_executor=lambda plan: execute_plan(plan, provider, self.confirm),
            )
            service.logger().info(
                f"mission/outbox store ready at {mission_db}; "
                f"artifact spool at {artifact_spool}"
            )
        except MissionError as exc:
            service.logger().error(
                f"mission delivery disabled: {exc}. Initialize with: "
                f"python -m nereid_agent.missions.migrate up --db {mission_db}"
            )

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
                    {
                        "plan_id": body.get("plan_id", ""),
                        "run_id": body.get("run_id", ""),
                    },
                )
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=502, detail=str(exc)) from exc

        async def emergency_stop_handler(req: Request) -> Any:
            # Deterministic stop: a separate route, never via the LLM/Plan
            # meta-tools. It bypasses confirmation tokens and Sage (both may
            # be unavailable in an emergency).
            return await asyncio.to_thread(provider.emergency_stop_all)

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

        def _mission_unavailable() -> HTTPException:
            return HTTPException(
                status_code=503,
                detail={
                    "code": "mission_store_unavailable",
                    "message": (
                        "Mission store is not migrated or unavailable; run "
                        f"python -m nereid_agent.missions.migrate up --db {mission_db}"
                    ),
                },
            )

        def _authenticate_mission_request(req: Request) -> None:
            # Authenticate before availability/body processing so a broken
            # Mission database cannot turn the edge auth policy into an
            # unauthenticated oracle.
            try:
                edge_auth.authenticate(
                    dict(req.headers), req.client.host if req.client else ""
                )
            except MissionError as exc:
                raise HTTPException(
                    status_code=exc.http_status,
                    detail={"code": exc.code, "message": str(exc)},
                ) from exc

        async def _mission_json_body(req: Request) -> dict[str, Any]:
            try:
                body = await req.json()
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(
                    status_code=400,
                    detail={"code": "invalid_json", "message": "request body must be valid JSON"},
                ) from exc
            if not isinstance(body, dict):
                raise HTTPException(
                    status_code=400,
                    detail={
                        "code": "invalid_request_body",
                        "message": "request body must be a JSON object",
                    },
                )
            return body

        async def delivery_handler(req: Request) -> Any:
            _authenticate_mission_request(req)
            if mission_handler is None:
                raise _mission_unavailable()
            body = await _mission_json_body(req)
            headers = dict(req.headers)
            client_host = req.client.host if req.client else ""
            try:
                response = await asyncio.to_thread(
                    mission_handler.handle, body, headers, client_host
                )
            except MissionError as exc:
                raise HTTPException(
                    status_code=exc.http_status,
                    detail={"code": exc.code, "message": str(exc)},
                ) from exc
            from fastapi.responses import JSONResponse

            return JSONResponse(status_code=response.status_code, content=response.body)

        async def mission_status_handler(req: Request) -> Any:
            _authenticate_mission_request(req)
            if mission_service is None:
                raise _mission_unavailable()
            body = await _mission_json_body(req)
            try:
                return await asyncio.to_thread(mission_service.handle_status_body, body)
            except MissionError as exc:
                raise HTTPException(
                    status_code=exc.http_status,
                    detail={"code": exc.code, "message": str(exc)},
                ) from exc

        async def mission_cancel_handler(req: Request) -> Any:
            _authenticate_mission_request(req)
            if mission_service is None:
                raise _mission_unavailable()
            body = await _mission_json_body(req)
            try:
                return await asyncio.to_thread(mission_service.handle_cancel_body, body)
            except MissionError as exc:
                raise HTTPException(
                    status_code=exc.http_status,
                    detail={"code": exc.code, "message": str(exc)},
                ) from exc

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
            ("/api/v3/agent/delivery", delivery_handler),
            ("/api/v3/agent/missions/status", mission_status_handler),
            ("/api/v3/agent/missions/cancel", mission_cancel_handler),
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
