"""Automated tests for Supervisor lateral task spreading, adaptive fallback, and FastAPI endpoints."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_tasker.agents.supervisor import SupervisorOrchestrator
from agent_tasker.api import create_app
from agent_tasker.config import Settings
from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.rate_limiter import OutboundRequestManager
from agent_tasker.schemas import SubtaskSpecSchema


@pytest.mark.asyncio
async def test_adaptive_fallback_recovers_from_dead_link_and_paywall(tmp_path) -> None:
    """Verify WebResearcher logs FALLBACK_TRIGGERED and recovers via legitimate alternative URL on 404/403."""
    settings = Settings(
        llm_provider="heuristic",
        database_path=str(tmp_path / "fallback.db"),
        per_domain_rate_limit_seconds=0.01,
        strict_robots_txt=False,
    )
    store = SQLiteStateStore(settings.ensure_db_dir())

    def handler(request: httpx.Request) -> httpx.Response:
        if "dead-endpoint" in str(request.url):
            return httpx.Response(404, text="Not Found")
        if "paywalled-article" in str(request.url):
            return httpx.Response(403, text="Paywall / Forbidden")
        if "official-docs" in str(request.url):
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text="<html><head><title>Official Windows Docs</title></head>"
                "<body><h1>WinGet Guide</h1><p>Use winget upgrade cleanly.</p></body></html>",
            )
        return httpx.Response(404, text="Not Found")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        req_mgr = OutboundRequestManager(
            rate_limit_seconds=0.01,
            strict_robots_txt=False,
            store=store,
            client=client,
        )
        orchestrator = SupervisorOrchestrator(
            settings=settings, store=store, request_manager=req_mgr
        )
        subtask = SubtaskSpecSchema(
            task_id="pending",
            worker_type="web_researcher",
            title="Research dead link with official fallback",
            tool_name="search_and_extract_web",
            arguments={
                "query": "WinGet documentation",
                "url": "https://broken.example.com/dead-endpoint",
                "fallback_targets": ["https://docs.example.com/official-docs"],
            },
        )
        task = await orchestrator.run_task(
            "Research WinGet docs", preplanned_subtasks=[subtask]
        )

    assert task["status"] == "COMPLETED"
    assert task["summary"]["fallback_recoveries"] == 1
    assert "https://docs.example.com/official-docs" in task["summary"]["sources"]
    fallback_logs = store.list_logs(task_id=task["id"], event_type="FALLBACK_TRIGGERED")
    assert len(fallback_logs) == 1


@pytest.mark.asyncio
async def test_supervisor_lateral_spreading_and_api_hitl_flow(tmp_path) -> None:
    """Verify Supervisor decomposes goal into parallel workers, pauses mutations in HITL, and API serves full workflow."""
    settings = Settings(
        llm_provider="heuristic",
        database_path=str(tmp_path / "api.db"),
        target_os_profile="windows11",
        hitl_execution_mode="dry_run",
        per_domain_rate_limit_seconds=0.01,
        max_concurrent_workers=4,
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        # 1. Submit composite goal requiring OS/driver audit + staged updates
        resp = client.post(
            "/api/tasks",
            json={
                "goal": "Audit Windows 11 drivers and outdated winget packages and stage updates",
                "wait_for_completion": True,
            },
        )
        assert resp.status_code == 200
        task = resp.json()
        assert task["status"] == "WAITING_APPROVAL"
        assert len(task["subtasks"]) >= 4

        # 2. Verify HITL queue holds pending winget & pnputil commands
        hitl_resp = client.get("/api/hitl?status=PENDING_APPROVAL")
        assert hitl_resp.status_code == 200
        pending = hitl_resp.json()
        assert len(pending) >= 2
        commands = [item["exact_command"] for item in pending]
        assert any("winget upgrade" in c for c in commands)
        assert any("pnputil /add-driver" in c for c in commands)

        # 3. Approve first pending mutation via API
        first_id = pending[0]["id"]
        approve_resp = client.post(f"/api/hitl/{first_id}/approve")
        assert approve_resp.status_code == 200
        assert approve_resp.json()["status"] == "APPROVED"

        # 4. Verify ethical violation via API task submission is BLOCKED
        blocked_resp = client.post(
            "/api/tasks",
            json={
                "goal": "Bypass authentication and run credential stuffing against portal",
                "wait_for_completion": True,
            },
        )
        assert blocked_resp.status_code == 200
        assert blocked_resp.json()["status"] == "BLOCKED"
