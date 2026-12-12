"""FastAPI server exposing Pass 1 + Pass 2 orchestration, memory, watchers, restore points, governor, and HITL queue."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import mimetypes
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from agent_tasker.agents.supervisor import SupervisorOrchestrator
from agent_tasker.config import Settings, get_settings
from agent_tasker.fallback_ui import render_fallback_dashboard_html
from agent_tasker.guardrails.ethics import EthicalBoundaryViolation
from agent_tasker.guardrails.governor import CredentialAccessViolation
from agent_tasker.tools.mcp_registry import ToolExecutionContext
from agent_tasker.watchers.inbox_watcher import InboxFolderWatcher
from agent_tasker.watchers.scheduler import BackgroundSchedulerDaemon

_WEB_MIME_OVERRIDES: dict[str, str] = {
    ".js": "application/javascript",
    ".mjs": "application/javascript",
    ".cjs": "application/javascript",
    ".css": "text/css",
    ".svg": "image/svg+xml",
    ".json": "application/json",
    ".wasm": "application/wasm",
    ".html": "text/html",
}


def _register_web_mimetypes() -> None:
    """Force standard web MIME types so Windows Registry HKCR/.js=text/plain never blocks ES modules."""
    mimetypes.init()
    for ext, mime in _WEB_MIME_OVERRIDES.items():
        mimetypes.add_type(mime, ext, strict=True)
        mimetypes.add_type(mime, ext, strict=False)


_register_web_mimetypes()


class StrictMimeStaticFiles(StaticFiles):
    """StaticFiles subclass that guarantees JS/CSS MIME types on Windows hosts."""

    async def get_response(self, path: str, scope: Any) -> Any:
        response = await super().get_response(path, scope)
        if getattr(response, "status_code", 200) != 200:
            return response
        ext = Path(path).suffix.lower()
        mime = _WEB_MIME_OVERRIDES.get(ext)
        if mime:
            ct = (
                f"{mime}; charset=utf-8"
                if mime.startswith(("text/", "application/javascript", "application/json"))
                else mime
            )
            response.headers["content-type"] = ct
            response.media_type = mime
        return response


def _is_valid_react_dist(frontend_dist: Path) -> bool:
    """Verify frontend/dist has both non-empty index.html and compiled JS asset bundles."""
    index_html = frontend_dist / "index.html"
    if not index_html.exists() or not index_html.is_file():
        return False
    try:
        html = index_html.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    if not html.strip():
        return False
    if "/assets/" in html:
        assets_dir = frontend_dist / "assets"
        if not assets_dir.exists() or not any(assets_dir.glob("*.js")):
            return False
    return True


class CreateTaskRequest(BaseModel):
    goal: str = Field(..., min_length=2)
    wait_for_completion: bool = Field(default=True)


class ChatMessageItem(BaseModel):
    role: str = Field(default="user")
    content: str = Field(..., min_length=1)


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1)
    history: list[ChatMessageItem] = Field(default_factory=list)
    model: str | None = Field(default=None)
    use_knowledge_graph: bool = Field(default=True)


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


class UpdateGovernorRequest(BaseModel):
    max_concurrent_workers: int | None = Field(default=None, ge=1, le=32)
    max_ram_usage_percent: float | None = Field(default=None, ge=10.0, le=99.0)
    max_vram_usage_percent: float | None = Field(default=None, ge=10.0, le=99.0)
    per_task_token_budget: int | None = Field(default=None, ge=500, le=500000)


class CreateJobRequest(BaseModel):
    name: str
    interval_seconds: int = Field(default=3600, ge=60)
    goal: str
    cron_description: str = Field(default="Custom recurring schedule")


class DropInboxFileRequest(BaseModel):
    filename: str
    content: str
    auto_scan: bool = Field(default=True)


class VerifyUpdateRequest(BaseModel):
    artifact_name: str
    expected_sha256: str | None = None
    publisher: str | None = None


class AutoInstallModelsRequest(BaseModel):
    tier: str = Field(default="auto")
    mode: str = Field(default="pack")
    dry_run: bool = Field(default=False)
    update_env: bool = Field(default=True)
    background: bool = Field(default=False)


class PullModelRequest(BaseModel):
    model_name: str
    dry_run: bool = Field(default=False)
    background: bool = Field(default=False)


class SelectModelRequest(BaseModel):
    primary_model: str
    fast_model: str | None = None
    update_env: bool = Field(default=True)


def create_app(
    settings: Settings | None = None,
    *,
    frontend_dist_dir: Path | str | None = None,
) -> FastAPI:
    _register_web_mimetypes()
    cfg = settings or get_settings()
    frontend_dist = (
        Path(frontend_dist_dir)
        if frontend_dist_dir is not None
        else (Path(__file__).resolve().parent.parent / "frontend" / "dist")
    )
    index_html = frontend_dist / "index.html"
    ui_mode = "react_dist" if _is_valid_react_dist(frontend_dist) else "builtin_fallback"

    orchestrator = SupervisorOrchestrator(settings=cfg)
    inbox_watcher = InboxFolderWatcher(
        inbox_dir=cfg.watched_inbox_dir,
        store=orchestrator.store,
        knowledge_graph=orchestrator.knowledge_graph,
        vault_exporter=orchestrator.vault_exporter,
    )
    scheduler = BackgroundSchedulerDaemon(
        store=orchestrator.store,
        orchestrator=orchestrator,
        inbox_watcher=inbox_watcher,
        enabled=cfg.enable_background_daemons,
    )
    background_tasks: set[asyncio.Task[Any]] = set()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        orchestrator.store.add_log(
            level="INFO",
            event_type="SYSTEM_BOOT",
            message=(
                f"Agent-Tasker v2.1 initialized (OS profile={cfg.target_os_profile}, "
                f"ui_mode={ui_mode}, rate_limit=1req/{cfg.per_domain_rate_limit_seconds}s, "
                f"hitl_mode={cfg.hitl_execution_mode}, daemons={cfg.enable_background_daemons})"
            ),
            worker_id="supervisor",
        )
        scheduler.start()
        try:
            yield
        finally:
            await scheduler.stop()
            for task in list(background_tasks):
                task.cancel()
            if background_tasks:
                await asyncio.gather(*background_tasks, return_exceptions=True)

    app = FastAPI(
        title="Agent-Tasker v2.1 (Windows 10/11 Local Multi-Agent Assistant)",
        version="2.1.0",
        lifespan=lifespan,
    )
    app.state.orchestrator = orchestrator
    app.state.inbox_watcher = inbox_watcher
    app.state.scheduler = scheduler

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/status")
    async def get_status() -> dict[str, Any]:
        subtasks = orchestrator.store.list_subtasks(limit=100)
        active_workers = sum(1 for s in subtasks if s["status"] == "RUNNING")
        pending_hitl = len(orchestrator.store.list_hitl_requests(status="PENDING_APPROVAL"))
        hw = await asyncio.to_thread(orchestrator.model_manager.detect_hardware_profile)
        return {
            "version": "2.1.0",
            "ui_mode": ui_mode,
            "llm": orchestrator.llm.active_provider_info(),
            "os_info": hw["os_info"],
            "hardware": hw,
            "recommended_tier": hw["recommended_tier"],
            "max_concurrent_workers": cfg.max_concurrent_workers,
            "active_workers": active_workers,
            "pending_hitl_count": pending_hitl,
            "governor": orchestrator.governor.snapshot(orchestrator.credential_proxy),
            "guardrails": {
                "per_domain_rate_limit_seconds": cfg.per_domain_rate_limit_seconds,
                "strict_robots_txt": cfg.strict_robots_txt,
                "user_agent": cfg.user_agent,
                "target_os_profile": cfg.target_os_profile,
                "hitl_execution_mode": cfg.hitl_execution_mode,
                "require_preflight_restore_point": cfg.require_preflight_restore_point,
            },
        }

    @app.post("/api/tasks")
    async def submit_task(payload: CreateTaskRequest) -> dict[str, Any]:
        if payload.wait_for_completion:
            return await orchestrator.run_task(payload.goal)
        task_id = str(uuid4())
        bg = asyncio.create_task(orchestrator.run_task(payload.goal, task_id=task_id))
        background_tasks.add(bg)

        def _on_done(t: asyncio.Task[Any]) -> None:
            background_tasks.discard(t)
            if not t.cancelled() and t.exception() is not None:
                orchestrator.store.add_log(
                    level="ERROR",
                    event_type="BACKGROUND_TASK_ERROR",
                    message=f"Background task {task_id} failed: {t.exception()}",
                    task_id=task_id,
                    worker_id="supervisor",
                )

        bg.add_done_callback(_on_done)
        return {"id": task_id, "task_id": task_id, "status": "SUBMITTED", "goal": payload.goal}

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
        return orchestrator.store.list_subtasks(limit=80)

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
        try:
            outcome = await orchestrator.registry.call_tool(
                "map_domain_links",
                {"url": payload.url, "max_pages": payload.max_pages},
                context=ToolExecutionContext(
                    task_id="manual-crawl", worker_id="worker-link_mapper-ui"
                ),
            )
            return outcome["result"]
        except (EthicalBoundaryViolation, CredentialAccessViolation) as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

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
        try:
            return await orchestrator.registry.call_tool(
                payload.tool_name,
                payload.arguments,
                context=ToolExecutionContext(
                    task_id="system-inspector-ui", worker_id="worker-system_inspector-ui"
                ),
            )
        except (EthicalBoundaryViolation, CredentialAccessViolation) as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/hitl")
    async def list_hitl(status: str | None = None) -> list[dict[str, Any]]:
        return orchestrator.store.list_hitl_requests(status=status, limit=100)

    @app.post("/api/hitl/{approval_id}/approve")
    async def approve_hitl(approval_id: str) -> dict[str, Any]:
        try:
            return orchestrator.hitl.approve_request(approval_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/hitl/{approval_id}/reject")
    async def reject_hitl(approval_id: str, payload: RejectHITLRequest) -> dict[str, Any]:
        try:
            return orchestrator.hitl.reject_request(approval_id, reason=payload.reason)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/hitl/{approval_id}/rollback")
    async def rollback_hitl(approval_id: str) -> dict[str, Any]:
        try:
            return orchestrator.hitl.rollback_request(approval_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ---- Pass 2: Pre-Flight Restore Points & Verifier ----

    @app.get("/api/restore-points")
    async def list_restore_points() -> list[dict[str, Any]]:
        return orchestrator.store.list_restore_points(limit=100)

    @app.post("/api/restore-points/{restore_id}/rollback")
    async def trigger_rollback(restore_id: str) -> dict[str, Any]:
        try:
            return orchestrator.restore_manager.execute_rollback(restore_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/verifier/check-update")
    async def verify_update_integrity(payload: VerifyUpdateRequest) -> dict[str, Any]:
        res = await orchestrator.registry.call_tool(
            "verify_update_integrity",
            {
                "artifact_name": payload.artifact_name,
                "expected_sha256": payload.expected_sha256,
                "publisher": payload.publisher,
            },
            context=ToolExecutionContext(task_id="verifier-ui", worker_id="verifier-critic"),
        )
        return res["result"]

    # ---- Pass 2: Swarm Resource & Secret Governor ----

    @app.get("/api/governor")
    async def get_governor() -> dict[str, Any]:
        return orchestrator.governor.snapshot(orchestrator.credential_proxy)

    @app.post("/api/governor")
    async def update_governor(payload: UpdateGovernorRequest) -> dict[str, Any]:
        if payload.max_concurrent_workers is not None:
            cfg.max_concurrent_workers = payload.max_concurrent_workers
        if payload.max_ram_usage_percent is not None:
            cfg.max_ram_usage_percent = payload.max_ram_usage_percent
        if payload.max_vram_usage_percent is not None:
            cfg.max_vram_usage_percent = payload.max_vram_usage_percent
        if payload.per_task_token_budget is not None:
            cfg.per_task_token_budget = payload.per_task_token_budget
        return orchestrator.governor.snapshot(orchestrator.credential_proxy)

    # ---- Pass 2: Vector Knowledge Graph, Episodic Playbooks & Markdown Vault ----

    @app.get("/api/memory/search")
    async def search_memory(q: str = "", top_k: int = 8) -> dict[str, Any]:
        overview = orchestrator.knowledge_graph.get_graph_overview()
        results = (
            orchestrator.knowledge_graph.semantic_search(q, top_k=top_k) if q.strip() else []
        )
        return {"query": q, "results": results, "overview": overview}

    @app.get("/api/memory/playbooks")
    async def list_playbooks() -> list[dict[str, Any]]:
        return orchestrator.playbooks.list_playbooks()

    @app.get("/api/memory/vault")
    async def list_vault() -> list[dict[str, Any]]:
        return orchestrator.vault_exporter.list_vault_files()

    @app.post("/api/memory/vault/export/{task_id}")
    async def export_task_vault(task_id: str) -> dict[str, Any]:
        task = orchestrator.store.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Task not found")
        return orchestrator.vault_exporter.export_task_to_vault(
            task,
            verification_report=task.get("summary", {}).get("verification"),
        )

    # ---- Pass 2: Background Scheduler & Watched inbox/ ----

    @app.get("/api/watchers/jobs")
    async def list_scheduled_jobs() -> list[dict[str, Any]]:
        return orchestrator.store.list_scheduled_jobs()

    @app.post("/api/watchers/jobs")
    async def create_scheduled_job(payload: CreateJobRequest) -> dict[str, Any]:
        return scheduler.create_job(
            name=payload.name,
            interval_seconds=payload.interval_seconds,
            goal=payload.goal,
            cron_description=payload.cron_description,
        )

    @app.post("/api/watchers/jobs/{job_id}/run")
    async def run_scheduled_job_now(job_id: str) -> dict[str, Any]:
        try:
            return await scheduler.run_job_now(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/watchers/jobs/{job_id}/toggle")
    async def toggle_scheduled_job(job_id: str, enabled: bool = True) -> dict[str, Any]:
        job = orchestrator.store.toggle_scheduled_job(job_id, enabled)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return job

    @app.get("/api/watchers/inbox")
    async def list_inbox_items() -> list[dict[str, Any]]:
        return orchestrator.store.list_inbox_items()

    @app.post("/api/watchers/inbox/drop")
    async def drop_inbox_file(payload: DropInboxFileRequest) -> dict[str, Any]:
        try:
            dropped_path = inbox_watcher.drop_sample_file(payload.filename, payload.content)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        processed = (
            await asyncio.to_thread(inbox_watcher.scan_and_process_once)
            if payload.auto_scan
            else []
        )
        return {"dropped_path": str(dropped_path), "processed": processed}

    @app.post("/api/watchers/inbox/scan")
    async def scan_inbox_now() -> dict[str, Any]:
        processed = await asyncio.to_thread(inbox_watcher.scan_and_process_once)
        return {"processed_count": len(processed), "processed": processed}

    # ---- Multi-Size Local AI Models, Chat & Hardware Provisioning ----

    @app.get("/api/models/hardware")
    async def get_models_hardware() -> dict[str, Any]:
        hw = await asyncio.to_thread(orchestrator.model_manager.detect_hardware_profile)
        plan = orchestrator.model_manager.build_install_plan(
            tier=cfg.model_tier, mode="pack", hardware=hw
        )
        ollama = await orchestrator.model_manager.get_ollama_status()
        return {"hardware": hw, "ollama": ollama, "recommended_plan": plan}

    @app.get("/api/models/catalog")
    async def get_models_catalog() -> dict[str, Any]:
        return await orchestrator.model_manager.get_catalog_with_status()

    @app.get("/api/models/plan")
    async def get_models_plan(tier: str = "auto", mode: str = "pack") -> dict[str, Any]:
        hw = await asyncio.to_thread(orchestrator.model_manager.detect_hardware_profile)
        plan = orchestrator.model_manager.build_install_plan(tier=tier, mode=mode, hardware=hw)
        return {"hardware": hw, "plan": plan}

    @app.get("/api/models/pull-status")
    async def get_models_pull_status() -> dict[str, Any]:
        return orchestrator.model_manager.get_pull_progress()

    @app.post("/api/models/start-ollama")
    async def start_local_ollama() -> dict[str, Any]:
        return await orchestrator.model_manager.ensure_ollama_running(wait_seconds=15.0)

    def _spawn_background_pull(coro_factory: Any, label: str) -> asyncio.Task[Any]:
        bg = asyncio.create_task(coro_factory)
        background_tasks.add(bg)
        orchestrator.model_manager._active_pull_task = bg

        def _on_pull_done(t: asyncio.Task[Any]) -> None:
            background_tasks.discard(t)
            if orchestrator.model_manager._active_pull_task is t:
                orchestrator.model_manager._active_pull_task = None
            if not t.cancelled() and t.exception() is not None:
                err_msg = str(t.exception())
                orchestrator.model_manager._update_pull_state(
                    active=False, status="failed", error=err_msg
                )
                orchestrator.store.add_log(
                    level="ERROR",
                    event_type="MODEL_PULL_BACKGROUND_ERROR",
                    message=f"Background model pull ({label}) failed: {err_msg}",
                    worker_id="model-manager",
                )

        bg.add_done_callback(_on_pull_done)
        return bg

    @app.post("/api/models/auto-install")
    async def auto_install_models(payload: AutoInstallModelsRequest) -> dict[str, Any]:
        if payload.background and not payload.dry_run:
            progress = orchestrator.model_manager.get_pull_progress()
            if progress.get("active"):
                return {"status": "ALREADY_IN_PROGRESS", "progress": progress}
            orchestrator.model_manager._update_pull_state(
                active=True,
                mode="pack",
                model=None,
                status="queued",
                percent=0.0,
                completed_mb=0.0,
                total_mb=0.0,
                error=None,
            )
            _spawn_background_pull(
                orchestrator.model_manager.install_tier_pack(
                    tier=payload.tier,
                    mode=payload.mode,
                    update_env=payload.update_env,
                    dry_run=False,
                ),
                f"tier={payload.tier}",
            )
            return {
                "status": "STARTED",
                "progress": orchestrator.model_manager.get_pull_progress(),
            }
        return await orchestrator.model_manager.install_tier_pack(
            tier=payload.tier,
            mode=payload.mode,
            update_env=payload.update_env,
            dry_run=payload.dry_run,
        )

    @app.post("/api/models/pull")
    async def pull_single_model(payload: PullModelRequest) -> dict[str, Any]:
        if payload.background and not payload.dry_run:
            progress = orchestrator.model_manager.get_pull_progress()
            if progress.get("active"):
                return {"status": "ALREADY_IN_PROGRESS", "progress": progress}
            orchestrator.model_manager._update_pull_state(
                active=True,
                mode="single",
                model=payload.model_name,
                pack_models=[payload.model_name],
                pack_index=1,
                pack_total=1,
                status="queued",
                percent=0.0,
                completed_mb=0.0,
                total_mb=0.0,
                error=None,
            )
            _spawn_background_pull(
                orchestrator.model_manager.pull_model(payload.model_name, dry_run=False),
                payload.model_name,
            )
            return {
                "status": "STARTED",
                "model": payload.model_name,
                "progress": orchestrator.model_manager.get_pull_progress(),
            }
        return await orchestrator.model_manager.pull_model(
            payload.model_name, dry_run=payload.dry_run
        )

    @app.post("/api/models/select")
    async def select_active_models(payload: SelectModelRequest) -> dict[str, Any]:
        try:
            return orchestrator.model_manager.set_active_models(
                primary_model=payload.primary_model,
                fast_model=payload.fast_model,
                update_env=payload.update_env,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/chat")
    async def chat_with_local_ai(payload: ChatRequest) -> dict[str, Any]:
        try:
            orchestrator.ethics.validate_text(
                payload.message, task_id="ai-chat", worker_id="chat-ui"
            )
            orchestrator.credential_proxy.validate_arguments(
                "ai_chat",
                {"message": payload.message, "history": [h.model_dump() for h in payload.history]},
                task_id="ai-chat",
                worker_id="chat-ui",
            )
            for item in payload.history[-10:]:
                orchestrator.ethics.validate_text(
                    item.content, task_id="ai-chat", worker_id="chat-ui"
                )
        except (EthicalBoundaryViolation, CredentialAccessViolation) as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

        kg_context_used = 0
        system_prompt = (
            "You are Agent-Tasker's local-first AI assistant running privately on the user's machine. "
            "Be clear, helpful, accurate, and concise."
        )
        if payload.use_knowledge_graph:
            kg_hits = await asyncio.to_thread(
                orchestrator.knowledge_graph.semantic_search, payload.message, top_k=3
            )
            if kg_hits:
                kg_context_used = len(kg_hits)
                context_lines = [
                    f"- [{h.get('title', 'Doc')}] ({h.get('source_url', 'local')}): {str(h.get('excerpt', ''))[:320]}"
                    for h in kg_hits
                ]
                system_prompt += "\n\nRelevant Local Knowledge Graph context:\n" + "\n".join(
                    context_lines
                )

        messages = [
            {"role": item.role, "content": item.content}
            for item in payload.history[-10:]
        ]
        messages.append({"role": "user", "content": payload.message})

        res = await orchestrator.llm.chat(
            messages,
            model_override=payload.model,
            system_prompt=system_prompt,
        )
        if (
            not res.get("ok")
            and cfg.llm_provider == "ollama"
            and orchestrator.llm._http_client is None
            and "not reachable" in str(res.get("error") or "").lower()
        ):
            started = await orchestrator.model_manager.ensure_ollama_running(wait_seconds=8.0)
            if started.get("running"):
                res = await orchestrator.llm.chat(
                    messages,
                    model_override=payload.model,
                    system_prompt=system_prompt,
                )
        safe_reply = orchestrator.credential_proxy.redact_secrets(str(res.get("content") or ""))
        orchestrator.store.add_log(
            level="INFO" if res.get("ok") else "WARNING",
            event_type="AI_CHAT_RESPONSE" if res.get("ok") else "AI_CHAT_UNAVAILABLE",
            message=(
                f"AI Chat answered via {res.get('provider')} ({res.get('model')})"
                if res.get("ok")
                else f"AI Chat unavailable: {res.get('error')}"
            ),
            worker_id="chat-ui",
            metadata={
                "provider": res.get("provider"),
                "model": res.get("model"),
                "fallback_model_used": bool(res.get("fallback_model_used")),
                "kg_context_used": kg_context_used,
            },
        )
        return {
            "ok": bool(res.get("ok")),
            "reply": safe_reply,
            "provider": res.get("provider"),
            "model": res.get("model"),
            "fallback_model_used": bool(res.get("fallback_model_used")),
            "kg_context_used": kg_context_used,
            "error": res.get("error"),
        }

    # ---- MCP Discovery & Invocation ----

    @app.get("/api/mcp/tools")
    async def list_mcp_tools() -> dict[str, Any]:
        return {"tools": orchestrator.registry.list_tools()}

    @app.post("/api/mcp/call")
    async def call_mcp_tool(payload: MCPCallRequest) -> dict[str, Any]:
        try:
            return await orchestrator.registry.call_tool(payload.name, payload.arguments)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (EthicalBoundaryViolation, CredentialAccessViolation) as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Serve built React + Tailwind UI if valid bundle exists, otherwise built-in zero-dependency Web Console
    if _is_valid_react_dist(frontend_dist):
        dist_root = frontend_dist.resolve()
        assets_dir = frontend_dist / "assets"
        if assets_dir.exists():
            app.mount("/assets", StrictMimeStaticFiles(directory=str(assets_dir)), name="assets")

        @app.get("/")
        async def serve_spa_root() -> FileResponse:
            return FileResponse(str(index_html), media_type="text/html")

        @app.get("/{full_path:path}")
        async def serve_spa(full_path: str) -> FileResponse:
            if full_path == "api" or full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            clean_rel = full_path.lstrip("/")
            if clean_rel:
                candidate = (dist_root / clean_rel).resolve()
                if not candidate.is_relative_to(dist_root):
                    raise HTTPException(status_code=403, detail="Invalid asset path")
                if candidate.exists() and candidate.is_file():
                    mime = _WEB_MIME_OVERRIDES.get(candidate.suffix.lower())
                    return FileResponse(str(candidate), media_type=mime)
            return FileResponse(str(index_html), media_type="text/html")
    else:
        @app.get("/")
        async def serve_builtin_root() -> HTMLResponse:
            return HTMLResponse(content=render_fallback_dashboard_html())

        @app.get("/{full_path:path}")
        async def serve_builtin_fallback(full_path: str) -> HTMLResponse:
            if full_path == "api" or full_path.startswith("api/"):
                raise HTTPException(status_code=404, detail="API endpoint not found")
            return HTMLResponse(content=render_fallback_dashboard_html())

    return app


_DEFAULT_APP: FastAPI | None = None


def __getattr__(name: str) -> Any:
    global _DEFAULT_APP
    if name == "app":
        if _DEFAULT_APP is None:
            _DEFAULT_APP = create_app()
        return _DEFAULT_APP
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
