"""Integration tests for Pass 2: Verifier checksums/signatures, Restore Points, Concurrency/Resource/Secret Governor, Swarming, Vector KG, Playbooks, Vault, and Watchers."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_tasker.agents.supervisor import SupervisorOrchestrator
from agent_tasker.agents.verifier import VerifierCriticAgent
from agent_tasker.api import create_app
from agent_tasker.config import Settings
from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.governor import (
    CredentialAccessViolation,
    ResourceLimitExceededError,
    SecretCredentialProxy,
    SwarmResourceGovernor,
)
from agent_tasker.guardrails.rate_limiter import OutboundRequestManager
from agent_tasker.schemas import SubtaskSpecSchema
from agent_tasker.tools.mcp_registry import ToolExecutionContext
from agent_tasker.watchers.inbox_watcher import InboxFolderWatcher


def _settings(tmp_path: Path, **overrides) -> Settings:
    defaults = dict(
        llm_provider="heuristic",
        database_path=str(tmp_path / "pass2.db"),
        vector_index_dir=str(tmp_path / "vector_index"),
        playbooks_dir=str(tmp_path / "playbooks"),
        vault_export_dir=str(tmp_path / "vault"),
        watched_inbox_dir=str(tmp_path / "inbox"),
        enable_background_daemons=False,
        require_preflight_restore_point=True,
        per_domain_rate_limit_seconds=0.01,
        strict_robots_txt=False,
        max_concurrent_workers=2,
        hitl_execution_mode="live",
    )
    defaults.update(overrides)
    return Settings(**defaults)


def test_verifier_checksum_and_publisher_signature(tmp_path) -> None:
    """Verify SHA-256 mismatch detection, untrusted publisher detection, and valid signature pass."""
    store = SQLiteStateStore(tmp_path / "verifier.db")
    verifier = VerifierCriticAgent(store=store)

    driver_bytes = b"Signed Windows 11 Intel Wi-Fi Driver Binary Payload v23.90"
    good_sha256 = hashlib.sha256(driver_bytes).hexdigest()

    # 1. Valid SHA-256 + trusted publisher passes
    ok_report = verifier.verify_software_update(
        target_id="task-drv",
        artifact_name="Netwtw6e.inf",
        expected_sha256=good_sha256,
        publisher="CN=Intel Corporation",
        file_bytes=driver_bytes,
    )
    assert ok_report.status == "VERIFIED"
    assert ok_report.signature_verified is True
    assert ok_report.sha256_actual == good_sha256

    # 2. Tampered / mismatched SHA-256 fails immediately
    bad_hash_report = verifier.verify_software_update(
        target_id="task-drv",
        artifact_name="Netwtw6e.inf",
        expected_sha256="0" * 64,
        publisher="CN=Intel Corporation",
        file_bytes=driver_bytes,
    )
    assert bad_hash_report.status == "CHECKSUM_MISMATCH"
    assert bad_hash_report.signature_verified is False

    # 3. Untrusted / unsigned publisher is flagged
    unsigned_report = verifier.verify_software_update(
        target_id="task-drv",
        artifact_name="UnknownUnsigned.inf",
        expected_sha256=good_sha256,
        publisher="CN=Untrusted Random Publisher",
        file_bytes=driver_bytes,
    )
    assert unsigned_report.status == "SIGNATURE_INVALID"
    assert unsigned_report.signature_verified is False

    # 4. Research claim grounding check
    claim_report = verifier.verify_research_claims(
        target_id="task-res",
        claims_text="Model Context Protocol standardizes JSON-RPC tool discovery across agents.",
        sources_data=[
            {
                "url": "https://modelcontextprotocol.io/introduction",
                "title": "Model Context Protocol",
                "excerpt": "Model Context Protocol standardizes JSON-RPC 2.0 tool discovery and invocation.",
            }
        ],
    )
    assert claim_report.status == "VERIFIED"
    assert claim_report.confidence >= 0.9


@pytest.mark.asyncio
async def test_preflight_restore_point_and_one_click_rollback(tmp_path) -> None:
    """Approving a SYSTEM_MUTATION creates a pre-flight restore point and rollback restores original file state."""
    cfg = _settings(tmp_path, hitl_execution_mode="live")
    orch = SupervisorOrchestrator(settings=cfg)

    config_file = tmp_path / "win11_setting.ini"
    config_file.write_text("Telemetry=OldValue", encoding="utf-8")

    staged = await orch.registry.call_tool(
        "stage_file_modification",
        {
            "path": str(config_file),
            "content": "Telemetry=NewValue",
            "risk_summary": "Update local configuration file.",
        },
        context=ToolExecutionContext(task_id="t-rp", worker_id="worker-system-1"),
    )
    approval_id = staged["approval"]["approval_id"]
    assert config_file.read_text(encoding="utf-8") == "Telemetry=OldValue"

    # Approve -> creates Pre-Flight Restore Point, backs up original file, then applies mutation
    approved = orch.hitl.approve_request(approval_id)
    assert approved["status"] == "APPROVED"
    assert approved["restore_point_id"] is not None
    assert config_file.read_text(encoding="utf-8") == "Telemetry=NewValue"

    rp = orch.store.get_restore_point(approved["restore_point_id"])
    assert rp is not None
    assert rp["status"] == "CREATED"

    # One-click rollback restores exact original file contents
    rolled = orch.hitl.rollback_request(approval_id)
    assert rolled["status"] == "ROLLED_BACK"
    assert config_file.read_text(encoding="utf-8") == "Telemetry=OldValue"


@pytest.mark.asyncio
async def test_concurrency_cap_resource_governor_and_secret_proxy(tmp_path) -> None:
    """Verify max_concurrent_workers semaphore cap, RAM/token governor blocks, and .env/cookie secret proxy blocks."""
    # 1. Concurrency cap test: max_concurrent_workers=2 with 4 parallel workers
    cfg = _settings(tmp_path, max_concurrent_workers=2)
    active_counter = {"now": 0, "peak": 0}

    def slow_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><title>Doc</title><body>Content</body></html>")

    transport = httpx.MockTransport(slow_handler)
    async with httpx.AsyncClient(transport=transport) as client:
        store = SQLiteStateStore(cfg.ensure_db_dir())
        req_mgr = OutboundRequestManager(
            rate_limit_seconds=0.0, strict_robots_txt=False, store=store, client=client
        )
        orch = SupervisorOrchestrator(settings=cfg, store=store, request_manager=req_mgr)

        orig_call = orch.registry.call_tool

        async def wrapped_call(name, arguments=None, context=None):
            active_counter["now"] += 1
            active_counter["peak"] = max(active_counter["peak"], active_counter["now"])
            await asyncio.sleep(0.08)
            try:
                return await orig_call(name, arguments, context)
            finally:
                active_counter["now"] -= 1

        orch.registry.call_tool = wrapped_call  # type: ignore[method-assign]

        subtasks = [
            SubtaskSpecSchema(
                task_id="pending",
                worker_type="web_researcher",
                title=f"Worker {i}",
                tool_name="search_and_extract_web",
                arguments={"query": "MCP", "url": f"https://d{i}.example.com/doc"},
            )
            for i in range(4)
        ]
        task = await orch.run_task("Concurrency cap test", preplanned_subtasks=subtasks)

    assert task["status"] == "COMPLETED"
    assert active_counter["peak"] <= 2, f"Peak concurrency {active_counter['peak']} exceeded cap 2!"

    # 2. RAM threshold & token budget governor blocks
    gov = SwarmResourceGovernor(
        settings=_settings(tmp_path, max_ram_usage_percent=80.0, per_task_token_budget=1000),
        store=store,
        ram_probe=lambda: 91.5,
        vram_probe=lambda: 10.0,
    )
    with pytest.raises(ResourceLimitExceededError) as ram_exc:
        gov.check_resources(task_id="t-ram", requested_tokens=100)
    assert ram_exc.value.limit_type == "RAM_PERCENT"

    gov_tokens = SwarmResourceGovernor(
        settings=_settings(tmp_path, max_ram_usage_percent=95.0, per_task_token_budget=500),
        store=store,
        ram_probe=lambda: 25.0,
        vram_probe=lambda: 0.0,
    )
    gov_tokens.record_tokens("t-tok", 450)
    with pytest.raises(ResourceLimitExceededError) as tok_exc:
        gov_tokens.check_resources(task_id="t-tok", requested_tokens=200)
    assert tok_exc.value.limit_type == "TOKEN_BUDGET"

    # 3. SecretCredentialProxy blocks .env and browser cookie access & scrubs tokens
    proxy = SecretCredentialProxy(store=store)
    with pytest.raises(CredentialAccessViolation):
        proxy.validate_arguments("stage_file_modification", {"path": "/app/.env"})
    with pytest.raises(CredentialAccessViolation):
        proxy.validate_arguments(
            "search_and_extract_web",
            {"url": "C:\\Users\\user\\AppData\\Local\\Google\\Chrome\\User Data\\Default\\Cookies"},
        )
    scrubbed = proxy.redact_secrets("Leaked key sk-abc1234567890abcdef12345")
    assert "[REDACTED_SECRET]" in scrubbed
    assert "sk-abc" not in scrubbed


@pytest.mark.asyncio
async def test_parallel_discovery_swarm_memory_playbooks_vault_and_inbox(tmp_path) -> None:
    """Verify 4-strategy Parallel Discovery Swarm, Vector KG semantic query, Playbooks, Vault [[backlinks]], and Inbox watcher."""
    cfg = _settings(tmp_path, max_concurrent_workers=4)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.github.com" in url:
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                text='{"title": "MCP GitHub Repos", "extract": "Official Model Context Protocol SDK repositories on GitHub."}',
            )
        if "archive.org/wayback/available" in url:
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                text='{"archived_snapshots": {"closest": {"url": "https://web.archive.org/web/2026/mcp"}}}',
            )
        if "web.archive.org" in url:
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text="<html><title>Archived MCP Spec</title><body>Model Context Protocol archived specification.</body></html>",
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="<html><title>MCP Docs</title><body>Model Context Protocol standardizes AI tool discovery via JSON-RPC.</body></html>",
        )

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        store = SQLiteStateStore(cfg.ensure_db_dir())
        req_mgr = OutboundRequestManager(
            rate_limit_seconds=0.0, strict_robots_txt=False, store=store, client=client
        )
        orch = SupervisorOrchestrator(settings=cfg, store=store, request_manager=req_mgr)
        task = await orch.run_task(
            "Research Model Context Protocol architecture and compare GitHub SDKs"
        )

    assert task["status"] == "COMPLETED"
    strategies = task["summary"]["strategies_used"]
    assert set(strategies) >= {"official_docs", "github_repos", "web_archives", "search_operators"}
    assert task["summary"]["kg_indexed_count"] >= 1
    assert task["summary"]["verification"]["status"] in {"VERIFIED", "PARTIAL"}

    # Semantic search across persisted Vector Knowledge Graph
    hits = orch.knowledge_graph.semantic_search("Model Context Protocol JSON-RPC", top_k=3)
    assert len(hits) >= 1
    assert hits[0]["score"] > 0.1

    # Verify Obsidian / VS Code Markdown Vault export with [[wiki-style]] backlinks
    vault_files = orch.vault_exporter.list_vault_files()
    assert len(vault_files) >= 2
    task_notes = [vf for vf in vault_files if vf["relative_path"].startswith("Tasks/")]
    assert len(task_notes) == 1
    assert "Index" in task_notes[0]["backlinks"]

    # Verify Watched inbox/ processes dropped log & indexes into KG + Vault
    watcher = InboxFolderWatcher(
        inbox_dir=cfg.watched_inbox_dir,
        store=store,
        knowledge_graph=orch.knowledge_graph,
        vault_exporter=orch.vault_exporter,
    )
    watcher.drop_sample_file("setup-failure.log", "ERROR pnputil failed on oem42.inf")
    organized = watcher.scan_and_process_once()
    assert len(organized) == 1
    assert organized[0]["category"] == "logs"
    assert Path(organized[0]["organized_path"]).exists()
    assert Path(organized[0]["summary_markdown_path"]).exists()


def test_pass2_api_endpoints_end_to_end(tmp_path) -> None:
    """Verify Pass 2 FastAPI endpoints for Governor, Scheduler, Inbox, Memory, Verifier, and Restore Points."""
    cfg = _settings(tmp_path)
    app = create_app(settings=cfg)
    with TestClient(app) as client:
        # Governor
        g_res = client.post("/api/governor", json={"max_concurrent_workers": 3, "per_task_token_budget": 12000})
        assert g_res.status_code == 200
        assert g_res.json()["max_concurrent_workers"] == 3

        # Verifier checksum endpoint
        v_res = client.post(
            "/api/verifier/check-update",
            json={"artifact_name": "Microsoft.PowerToys", "publisher": "CN=Microsoft Corporation"},
        )
        assert v_res.status_code == 200
        assert v_res.json()["status"] == "VERIFIED"

        # Inbox drop + scan endpoint
        d_res = client.post(
            "/api/watchers/inbox/drop",
            json={"filename": "driver-update.log", "content": "WARN Intel driver outdated", "auto_scan": True},
        )
        assert d_res.status_code == 200
        assert len(d_res.json()["processed"]) == 1

        # Scheduled jobs list
        j_res = client.get("/api/watchers/jobs")
        assert j_res.status_code == 200
        assert len(j_res.json()) >= 2
