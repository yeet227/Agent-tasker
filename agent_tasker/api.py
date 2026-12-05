"""FastAPI server exposing orchestration, MCP tools, link graphs, system inspector, and HITL queue."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from agent_tasker.agents.supervisor import SupervisorOrchestrator
from agent_tasker.config import Settings, get_settings
from agent_tasker.tools.mcp_registry import ToolExecutionContext


class CreateTaskRequest(BaseModel):
    goal: str = Field(..., min_length=2)
    wait_for_completion: bool = Field(default=True)


class CrawlGraphRequest(BaseModel):
    url: str
    max_pages: int = Field(default=3, ge=1, le=6)


class StageMutationRequest(BaseModel):
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class RejectHITLRequest(BaseModel):
    reason: str = Field(default="Rejected by user from Web UI")


class MCPCallRequest(BaseModel):
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    orchestrator = SupervisorOrchestrator(settings=cfg)
    background_tasks: set[asyncio.Task[Any]] = set()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        orchestrator.store.add_log(
            level="INFO",
            event_type="SYSTEM_BOOT",
            message=(
                f"Agent-Tasker v1 initialized (OS profile={cfg.target_os_profile}, "
                f"rate_limit=1req/{cfg.per_domain_rate_limit_seconds}s, "
                f"hitl_mode={cfg.hitl_execution_mode})"
            ),
            worker_id="supervisor",
        )
        yield

    app = FastAPI(
        title="Agent-Tasker (Windows 11 Local Multi-Agent Assistant)",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.orchestrator = orchestrator

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/status")
    async def get_status() -> dict[str, Any]:
        subtasks = orchestrator.store.list_subtasks(limit=100)
        active_workers = sum(1 for s in subtasks if s["status"] == "RUNNING")
        pending_hitl = len(orchestrator.store.list_hitl_requests(status="PENDING_APPROVAL"))
        return {
            "version": "1.0.0",
            "llm": orchestrator.llm.active_provider_info(),
            "max_concurrent_workers": cfg.max_concurrent_workers,
            "active_workers": active_workers,
            "pending_hitl_count": pending_hitl,
            "guardrails": {
                "per_domain_rate_limit_seconds": cfg.per_domain_rate_limit_seconds,
                "strict_robots_txt": cfg.strict_robots_txt,
                "user_agent": cfg.user_agent,
                "target_os_profile": cfg.target_os_profile,
                "hitl_execution_mode": cfg.hitl_execution_mode,
            },
        }

    @app.post("/api/tasks")
    async def submit_task(payload: CreateTaskRequest) -> dict[str, Any]:
        if payload.wait_for_completion:
            return await orchestrator.run_task(payload.goal)
        bg = asyncio.create_task(orchestrator.run_task(payload.goal))
        background_tasks.add(bg)
        bg.add_done_callback(background_tasks.discard)
        return {"status": "SUBMITTED", "goal": payload.goal}

    @app.get("/api/tasks")
    async def list_tasks() -> list[dict[str, Any]]:
        return orchestrator.store.list_tasks(limit=30)

    @app.get("/api/tasks/{task_id}")
    async def get_task(task_id: str) -> dict[str, Any]:
        task = orchestrator.store.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found")
        return task

    @app.get("/api/workers")
    async def list_workers() -> list[dict[str, Any]]:
        return orchestrator.store.list_subtasks(limit=60)

    @app.get("/api/logs")
    async def list_logs(
        task_id: str | None = None,
        level: str | None = None,
        event_type: str | None = None,
        limit: int = 150,
    ) -> list[dict[str, Any]]:
        return orchestrator.store.list_logs(
            task_id=task_id, level=level, event_type=event_type, limit=limit
        )

    @app.get("/api/link-graphs")
    async def list_link_graphs(task_id: str | None = None) -> list[dict[str, Any]]:
        return orchestrator.store.list_link_graphs(task_id=task_id, limit=20)

    @app.post("/api/link-graphs/crawl")
    async def crawl_link_graph(payload: CrawlGraphRequest) -> dict[str, Any]:
        outcome = await orchestrator.registry.call_tool(
            "map_domain_links",
            {"url": payload.url, "max_pages": payload.max_pages},
            context=ToolExecutionContext(task_id="manual-crawl", worker_id="worker-link_mapper-ui"),
        )
        return outcome["result"]

    @app.get("/api/system-inspector")
    async def inspect_system() -> dict[str, Any]:
        health = (await orchestrator.registry.call_tool("inspect_os_health"))["result"]
        packages = (await orchestrator.registry.call_tool("inspect_installed_packages"))["result"]
        drivers = (await orchestrator.registry.call_tool("inspect_device_drivers"))["result"]
        return {"health": health, "packages": packages, "drivers": drivers}

    @app.post("/api/system-inspector/stage")
    async def stage_remediation(payload: StageMutationRequest) -> dict[str, Any]:
        if payload.tool_name not in {
            "stage_package_update",
            "stage_driver_update",
            "stage_file_modification",
        }:
            raise HTTPException(status_code=400, detail="Invalid mutation stager tool")
        return await orchestrator.registry.call_tool(
            payload.tool_name,
            payload.arguments,
            context=ToolExecutionContext(task_id="system-inspector-ui", worker_id="worker-system_inspector-ui"),
        )

    @app.get("/api/hitl")
    async def list_hitl(status: str | None = None) -> list[dict[str, Any]]:
        return orchestrator.store.list_hitl_requests(status=status, limit=100)

    @app.post("/api/hitl/{approval_id}/approve")
    async def approve_hitl(approval_id: str) -> dict[str, Any]:
        try:
            return orchestrator.hitl.approve_request(approval_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/hitl/{approval_id}/reject")
    async def reject_hitl(approval_id: str, payload: RejectHITLRequest) -> dict[str, Any]:
        try:
            return orchestrator.hitl.reject_request(approval_id, reason=payload.reason)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/mcp/tools")
    async def list_mcp_tools() -> dict[str, Any]:
        return {"tools": orchestrator.registry.list_tools()}

    @app.post("/api/mcp/call")
    async def call_mcp_tool(payload: MCPCallRequest) -> dict[str, Any]:
        try:
            return await orchestrator.registry.call_tool(payload.name, payload.arguments)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Serve built React + Tailwind UI if present
    frontend_dist = Path(__file__).resolve().parent.parent / "frontend" / "dist"
    if frontend_dist.exists():
        assets_dir = frontend_dist / "assets"
        if assets_dir.exists():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/{full_path:path}")
        async def serve_spa(full_path: str) -> FileResponse:
            candidate = frontend_dist / full_path
            if full_path and candidate.exists() and candidate.is_file():
                return FileResponse(str(candidate))
            return FileResponse(str(frontend_dist / "index.html"))

    return app


app = create_app()
