"""Comprehensive data-integrity, concurrency, security, logic, and setup regression tests."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_tasker.agents.supervisor import SupervisorOrchestrator
from agent_tasker.agents.verifier import VerifierCriticAgent
from agent_tasker.api import create_app
from agent_tasker.config import Settings
from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.ethics import EthicalGuardrailEngine
from agent_tasker.guardrails.governor import (
    CredentialAccessViolation,
    SecretCredentialProxy,
    SwarmResourceGovernor,
)
from agent_tasker.guardrails.hitl import HITLGatekeeper
from agent_tasker.guardrails.rate_limiter import OutboundRequestManager, RobotsTxtDisallowedError
from agent_tasker.guardrails.restore_point import RestorePointManager
from agent_tasker.memory.knowledge_graph import LocalVectorKnowledgeGraph
from agent_tasker.memory.playbooks import PlaybookMemoryStore
from agent_tasker.memory.vault_exporter import MarkdownVaultExporter, _safe_note_name
from agent_tasker.models.manager import LocalModelManager, update_env_file
from agent_tasker.schemas import ActionCategory, SubtaskSpecSchema
from agent_tasker.tools.mcp_registry import MCPToolDefinition, MCPToolRegistry, ToolExecutionContext
from agent_tasker.tools.system_inspector import SystemInspectorService, _parse_winget_upgrade_output
from agent_tasker.watchers.inbox_watcher import InboxFolderWatcher
from agent_tasker.watchers.scheduler import BackgroundSchedulerDaemon

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_database_closes_connections_creates_indexes_and_handles_corrupt_json(tmp_path) -> None:
    db_path = tmp_path / "integrity.db"
    opened: list[sqlite3.Connection] = []
    closed_flags: list[bool] = []
    real_connect = sqlite3.connect

    class TrackingConnection(sqlite3.Connection):
        def close(self) -> None:
            closed_flags.append(True)
            super().close()

    def tracking_connect(*args, **kwargs):
        kwargs["factory"] = TrackingConnection
        conn = real_connect(*args, **kwargs)
        opened.append(conn)
        return conn

    import agent_tasker.database as db_mod

    orig_connect = db_mod.sqlite3.connect
    db_mod.sqlite3.connect = tracking_connect
    try:
        store = SQLiteStateStore(db_path)
        store.create_task("t-1", "Goal 1")
        store.add_log("INFO", "TEST", "msg", task_id="t-1")
        assert len(opened) >= 3
        assert len(closed_flags) == len(opened), "Every SQLite connection must be closed"

        # Inject corrupted JSON and ensure readers recover cleanly without crashing
        with real_connect(str(db_path)) as raw:
            raw.execute("UPDATE tasks SET summary_json = '{bad-json' WHERE id = 't-1'")
            raw.execute("UPDATE logs SET metadata_json = 'not-json' WHERE task_id = 't-1'")
            idx_names = {
                r[0]
                for r in raw.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
            }
            assert "idx_subtasks_task_id" in idx_names
            assert "idx_hitl_task_status" in idx_names
            assert "idx_kg_docs_source" in idx_names
            assert "idx_kg_rels_triple" in idx_names

        task = store.get_task("t-1")
        assert task is not None and task["summary"] == {}
        tasks = store.list_tasks()
        assert len(tasks) == 1 and tasks[0]["summary"] == {}
        logs = store.list_logs(task_id="t-1")
        assert len(logs) == 1 and logs[0]["metadata"] == {}
    finally:
        db_mod.sqlite3.connect = orig_connect


def test_concurrent_hitl_approve_executes_once_and_syncs_task_status(tmp_path) -> None:
    store = SQLiteStateStore(tmp_path / "hitl_race.db")
    hitl = HITLGatekeeper(store=store, execution_mode="live", require_preflight_restore_point=True)
    exec_counter = {"count": 0}

    def run_once(args: dict) -> dict:
        exec_counter["count"] += 1
        return {"output": f"Applied #{exec_counter['count']}"}

    hitl.register_mutation_executor("stage_package_update", run_once)
    store.create_task("task-sync", "Upgrade package", status="WAITING_APPROVAL")
    store.create_subtask(
        "sub-sync",
        "task-sync",
        "system_inspector",
        "Stage PowerToys",
        "stage_package_update",
        {"package_id": "Microsoft.PowerToys"},
        "worker-1",
        status="WAITING_APPROVAL",
    )
    pending = hitl.stage_mutation(
        task_id="task-sync",
        subtask_id="sub-sync",
        worker_id="worker-1",
        tool_name="stage_package_update",
        exact_command="winget upgrade --id Microsoft.PowerToys",
        risk_summary="Upgrade package",
    )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: hitl.approve_request(pending.approval_id), range(8)))

    assert exec_counter["count"] == 1, "Concurrent HITL approval must only execute mutation ONCE"
    assert all(r["status"] == "APPROVED" for r in results)

    subtask = store.get_subtask("sub-sync")
    assert subtask is not None and subtask["status"] == "COMPLETED"
    assert "hitl_resolution" in subtask["result"]
    parent_task = store.get_task("task-sync")
    assert parent_task is not None and parent_task["status"] == "COMPLETED"


def test_hitl_abort_on_restore_failure_and_binary_atomic_rollback(tmp_path) -> None:
    store = SQLiteStateStore(tmp_path / "restore_integrity.db")
    bin_file = tmp_path / "firmware.bin"
    original_bytes = b"\xff\xfe\x00\x89PNG\r\n\x1a\nBINARY_PAYLOAD"
    bin_file.write_bytes(original_bytes)

    rp_mgr = RestorePointManager(store=store, os_profile="windows10", execution_mode="dry_run")
    rp = rp_mgr.create_preflight_restore_point(
        approval_id="app-bin",
        task_id="task-bin",
        tool_name="stage_file_modification",
        exact_command="Write firmware.bin",
        arguments={"path": str(bin_file)},
    )
    # Overwrite with different binary payload
    bin_file.write_bytes(b"CORRUPTED_BYTES")
    rolled = rp_mgr.execute_rollback(rp["id"])
    assert rolled["status"] == "ROLLED_BACK"
    assert bin_file.read_bytes() == original_bytes

    # Double rollback stays idempotent
    rolled_again = rp_mgr.execute_rollback(rp["id"])
    assert rolled_again["status"] == "ROLLED_BACK"

    # Winget/choco rollback commands must NOT use PS 7 && chaining
    pkg_rp = rp_mgr.create_preflight_restore_point(
        approval_id="app-pkg",
        task_id="task-pkg",
        tool_name="stage_package_update",
        exact_command="winget upgrade --id Git.Git; malicious",
        arguments={"package_id": "Git.Git"},
    )
    assert "&&" not in pkg_rp["rollback_command"]
    assert "$LASTEXITCODE -eq 0" in pkg_rp["rollback_command"]

    # Empty path rejected & failed rollback marks FAILED (never ROLLED_BACK)
    with pytest.raises(ValueError):
        rp_mgr.create_preflight_restore_point(
            approval_id="app-empty",
            task_id="task-empty",
            tool_name="stage_file_modification",
            exact_command="Write",
            arguments={"path": "   "},
        )

    bad_rp = store.create_restore_point(
        restore_id="rp-bad",
        approval_id="a-bad",
        task_id="t-bad",
        description="Bad path rollback",
        os_profile="windows10",
        snapshot_command="snap",
        rollback_command="rollback",
        backup_payload={
            "tool_name": "stage_file_modification",
            "path": str(tmp_path),  # directory, cannot write bytes over dir
            "existed_before": True,
            "prior_content_b64": "YWJj",
        },
    )
    failed_rp = rp_mgr.execute_rollback(bad_rp["id"])
    assert failed_rp["status"] == "FAILED"

    # If pre-flight restore point creation fails, HITL approval aborts & remains PENDING_APPROVAL
    class FailingRestoreMgr(RestorePointManager):
        def create_preflight_restore_point(self, **kwargs):
            raise OSError("VSS service disabled")

    hitl = HITLGatekeeper(
        store=store,
        execution_mode="live",
        require_preflight_restore_point=True,
        restore_manager=FailingRestoreMgr(store=store),
    )
    executed = {"ran": False}
    hitl.register_mutation_executor("stage_package_update", lambda _: executed.update(ran=True) or {})
    req = hitl.stage_mutation(
        task_id="t-abort",
        subtask_id=None,
        worker_id="w-1",
        tool_name="stage_package_update",
        exact_command="winget upgrade --id Microsoft.PowerToys",
        risk_summary="test",
    )
    with pytest.raises(RuntimeError, match="Pre-flight restore point failed"):
        hitl.approve_request(req.approval_id)
    assert executed["ran"] is False
    assert store.get_hitl_request(req.approval_id)["status"] == "PENDING_APPROVAL"


def test_kg_dedup_vault_backlink_merge_and_playbook_safety(tmp_path) -> None:
    store = SQLiteStateStore(tmp_path / "memory.db")
    kg = LocalVectorKnowledgeGraph(store=store, index_dir=tmp_path / "vec")

    r1 = kg.add_document(
        title="WinGet Docs",
        content="Windows 11 winget usage with key sk-1234567890abcdef123456",
        source_url="https://learn.microsoft.com/winget",
        task_id="t-1",
    )
    r2 = kg.add_document(
        title="WinGet Docs",
        content="Windows 11 winget usage with key sk-1234567890abcdef123456",
        source_url="https://learn.microsoft.com/winget",
        task_id="t-2",
    )
    assert r1["doc_id"] == r2["doc_id"]
    overview = kg.get_graph_overview()
    assert overview["total_documents"] == 1
    stored_doc = store.list_kg_documents()[0]
    assert "sk-123456" not in stored_doc["content"]
    assert "[REDACTED_SECRET]" in stored_doc["content"]

    rels = store.list_kg_relationships()
    assert len(rels) >= 1 and rels[0]["weight"] == 2.0

    # Vault exporter preserves prior [[Task-...]] backlinks on Domain entity notes
    vault = MarkdownVaultExporter(vault_dir=tmp_path / "vault")
    vault.export_task_to_vault(
        {
            "id": "aaaa1111-0000-0000-0000-000000000001",
            "goal": "First research secret sk-abcdef1234567890abcdef",
            "status": "COMPLETED",
            "summary": {
                "sources": ["https://learn.microsoft.com/page1"],
                "report_markdown": "Found winget docs.",
            },
        }
    )
    vault.export_task_to_vault(
        {
            "id": "bbbb2222-0000-0000-0000-000000000002",
            "goal": "Second research",
            "status": "COMPLETED",
            "summary": {
                "sources": ["https://learn.microsoft.com/page2"],
                "report_markdown": "Found winget updates.",
            },
        }
    )
    entity_note = (tmp_path / "vault" / "Entities" / "Domain-learn.microsoft.com.md").read_text(
        encoding="utf-8"
    )
    assert "[[Task-aaaa1111]]" in entity_note
    assert "[[Task-bbbb2222]]" in entity_note
    assert "https://learn.microsoft.com/page1" in entity_note
    assert "https://learn.microsoft.com/page2" in entity_note
    task1_note = (tmp_path / "vault" / "Tasks" / "Task-aaaa1111.md").read_text(encoding="utf-8")
    assert "sk-abcdef" not in task1_note

    # Windows reserved names & trailing dots sanitized safely
    assert _safe_note_name("CON") == "Note-CON"
    assert not _safe_note_name("foo..").endswith(".")

    # Playbook YAML safety & empty trigger guard
    pb_store = PlaybookMemoryStore(store=store, playbooks_dir=tmp_path / "playbooks")
    pb_store.save_playbook(
        title='Handle "Quoted": Error',
        trigger_pattern="  ",
        obstacle_type="HTTP 404",
        workaround_steps=["Use archive with token sk-1234567890abcdef123456"],
    )
    assert pb_store.find_matching_playbooks("completely unrelated goal") == []


def test_inbox_corrupt_pdf_quarantine_and_path_traversal_block(tmp_path) -> None:
    store = SQLiteStateStore(tmp_path / "inbox.db")
    kg = LocalVectorKnowledgeGraph(store=store, index_dir=tmp_path / "vec")
    vault = MarkdownVaultExporter(vault_dir=tmp_path / "vault")
    watcher = InboxFolderWatcher(
        inbox_dir=tmp_path / "inbox",
        store=store,
        knowledge_graph=kg,
        vault_exporter=vault,
    )

    with pytest.raises(ValueError):
        watcher.drop_sample_file("../outside.txt", "bad")

    # Drop a corrupt PDF alongside a valid log file
    watcher.drop_sample_file("corrupt.pdf", b"%PDF-1.4\n%%corrupted-garbage-not-valid-xref")
    watcher.drop_sample_file("app.log", "ERROR pnputil failed\nToken ghp_abcdefghijklmnopqrstuvwxyz")

    items = watcher.scan_and_process_once()
    assert len(items) == 1
    assert items[0]["original_filename"] == "app.log"
    failed_files = list((tmp_path / "inbox" / "failed").glob("corrupt.pdf"))
    assert len(failed_files) == 1
    assert (tmp_path / "inbox" / "failed" / "corrupt.pdf.error.txt").exists()

    # Duplicate filename drop does not overwrite previous organized file
    watcher.drop_sample_file("app.log", "ERROR pnputil failed\nToken ghp_abcdefghijklmnopqrstuvwxyz")
    items2 = watcher.scan_and_process_once()
    assert len(items2) == 1
    assert items2[0]["organized_path"] != items[0]["organized_path"]
    assert Path(items[0]["organized_path"]).exists()
    assert Path(items2[0]["organized_path"]).exists()


@pytest.mark.asyncio
async def test_scheduler_runs_due_new_jobs_and_blocks_overlap(tmp_path) -> None:
    cfg = Settings(
        llm_provider="heuristic",
        database_path=str(tmp_path / "sched.db"),
        vector_index_dir=str(tmp_path / "vec"),
        playbooks_dir=str(tmp_path / "pb"),
        vault_export_dir=str(tmp_path / "vault"),
        watched_inbox_dir=str(tmp_path / "inbox"),
        enable_background_daemons=False,
    )
    orch = SupervisorOrchestrator(settings=cfg)
    watcher = InboxFolderWatcher(
        inbox_dir=cfg.watched_inbox_dir,
        store=orch.store,
        knowledge_graph=orch.knowledge_graph,
        vault_exporter=orch.vault_exporter,
    )
    scheduler = BackgroundSchedulerDaemon(
        store=orch.store, orchestrator=orch, inbox_watcher=watcher, enabled=True
    )

    past_iso = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
    due_job = orch.store.upsert_scheduled_job(
        job_id="job-due-new",
        name="Immediate Custom Job",
        cron_description="Once",
        interval_seconds=120,
        goal="Inspect system health",
        enabled=True,
        next_run_at=past_iso,
        update_if_exists=True,
    )
    assert due_job["run_count"] == 0

    await scheduler.run_pending_cycle()
    jobs = {j["id"]: j for j in orch.store.list_scheduled_jobs()}
    assert jobs["job-due-new"]["run_count"] == 1

    # Overlap guard
    scheduler._running_jobs.add("job-due-new")
    try:
        with pytest.raises(RuntimeError, match="already running"):
            await scheduler.run_job_now("job-due-new")
    finally:
        scheduler._running_jobs.discard("job-due-new")


@pytest.mark.asyncio
async def test_verifier_and_mcp_registry_security_fixes(tmp_path, monkeypatch) -> None:
    store = SQLiteStateStore(tmp_path / "verifier_sec.db")
    verifier = VerifierCriticAgent(store=store)

    # 1. Spoofed publisher must NOT match TRUSTED_PUBLISHERS
    spoof = verifier.verify_software_update(
        target_id="t1",
        artifact_name="BadPkg",
        publisher="CN=Evil Microsoft Corporation",
        file_bytes=b"payload",
    )
    assert spoof.status == "SIGNATURE_INVALID"
    assert spoof.signature_verified is False

    # 2. Missing explicit file_path must FLAGGED rather than fabricating checksum match
    missing = verifier.verify_software_update(
        target_id="t2",
        artifact_name="MissingInstaller.exe",
        expected_sha256="a" * 64,
        publisher="CN=Microsoft Corporation",
        file_path=str(tmp_path / "does-not-exist.exe"),
    )
    assert missing.status == "FLAGGED"
    assert missing.sha256_actual is None

    # 3. Windows Authenticode "Invalid" status must NOT pass substring check or fallback string
    dummy_bin = tmp_path / "driver.sys"
    dummy_bin.write_bytes(b"driver-bytes")
    monkeypatch.setattr("agent_tasker.agents.verifier.platform.system", lambda: "Windows")
    monkeypatch.setattr(
        "agent_tasker.agents.verifier.subprocess.run",
        lambda *a, **kw: subprocess.CompletedProcess(args=a[0], returncode=0, stdout="Invalid\n", stderr=""),
    )
    auth_fail = verifier.verify_software_update(
        target_id="t3",
        artifact_name="driver.sys",
        publisher="CN=Microsoft Corporation",
        file_path=str(dummy_bin),
    )
    assert auth_fail.status == "SIGNATURE_INVALID"
    assert auth_fail.signature_verified is False

    # 4. Unknown package in MCPToolRegistry is not attributed to GitForWindows, and checksum mismatch -> HIGH risk
    hitl = HITLGatekeeper(store=store, execution_mode="dry_run")
    reg = MCPToolRegistry(store=store, ethics=EthicalGuardrailEngine(store), hitl=hitl, verifier=verifier)
    reg.register_tool(
        MCPToolDefinition(
            name="stage_package_update",
            description="test",
            input_schema={"type": "object"},
            category=ActionCategory.SYSTEM_MUTATION,
            risk_summary="base",
            command_builder=lambda a: f"winget upgrade --id {a.get('package_id')}",
        )
    )
    staged = await reg.call_tool("stage_package_update", {"package_id": "UnknownVendor.App"})
    assert staged["approval"]["signature_verified"] is False
    assert staged["approval"]["risk_level"] == "HIGH"

    # Extra kwargs from LLM filtered cleanly on non-kwargs READ_ONLY tools
    reg.register_tool(
        MCPToolDefinition(
            name="narrow_tool",
            description="narrow",
            input_schema={"type": "object"},
            category=ActionCategory.READ_ONLY,
            risk_summary="ro",
            handler=lambda url: {"url": url},
        )
    )
    narrow_res = await reg.call_tool("narrow_tool", {"url": "https://example.com", "extra_junk": 123})
    assert narrow_res["result"] == {"url": "https://example.com"}


@pytest.mark.asyncio
async def test_redirect_enforces_robots_and_rate_limit_and_secret_proxy_nesting(tmp_path) -> None:
    store = SQLiteStateStore(tmp_path / "redir.db")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "first.test":
            return httpx.Response(302, headers={"Location": "https://blocked.test/secret"})
        if request.url.host == "blocked.test" and request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /secret\n")
        return httpx.Response(200, text="OK")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        mgr = OutboundRequestManager(
            rate_limit_seconds=0.05,
            strict_robots_txt=True,
            store=store,
            client=client,
        )
        with pytest.raises(RobotsTxtDisallowedError):
            await mgr.get("https://first.test/go", skip_robots=False)

        with pytest.raises(ValueError, match="http://"):
            await mgr.get("file:///etc/passwd")

    # Cross-domain redirect also enforces rate limit on destination domain
    timestamps: list[float] = []

    def redir_rate_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "hop.test":
            return httpx.Response(302, headers={"Location": "https://dest.test/page"})
        timestamps.append(time.monotonic())
        return httpx.Response(200, text="dest ok")

    async with httpx.AsyncClient(transport=httpx.MockTransport(redir_rate_handler)) as client2:
        mgr2 = OutboundRequestManager(
            rate_limit_seconds=0.5,
            strict_robots_txt=False,
            store=store,
            client=client2,
        )
        await mgr2.get("https://dest.test/initial", skip_robots=True)
        await mgr2.get("https://hop.test/redir", skip_robots=True)
    assert len(timestamps) == 2
    assert (timestamps[1] - timestamps[0]) >= 0.45

    # Nested dict, embedded .env, .git/config, and Slack token scrubbing
    proxy = SecretCredentialProxy(store=store)
    with pytest.raises(CredentialAccessViolation):
        proxy.validate_arguments("search", {"nested": {"cmd": "cat .env && ls"}})
    with pytest.raises(CredentialAccessViolation):
        proxy.validate_arguments("search", {"path": r"C:\repo\.git\config"})
    scrubbed = proxy.redact_secrets("Token xoxb-1234567890-abcdef123456 leaked")
    assert "[REDACTED_SECRET]" in scrubbed and "xoxb-" not in scrubbed


@pytest.mark.asyncio
async def test_model_manager_error_payloads_dry_run_and_atomic_env(tmp_path) -> None:
    env_file = tmp_path / ".env"
    # BOM-prefixed .env file from Windows PowerShell 5.1
    env_file.write_bytes(b"\xef\xbb\xbfOLLAMA_MODEL=llama3.1:8b\nOPENAI_API_KEY=keep-secret\n")

    def ollama_error_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": []})
        if request.url.path == "/api/pull":
            return httpx.Response(200, json={"error": "pull model manifest: file does not exist"})
        return httpx.Response(404)

    settings = Settings(database_path=str(tmp_path / "m.db"), ollama_model="llama3.1:8b")
    async with httpx.AsyncClient(transport=httpx.MockTransport(ollama_error_handler)) as client:
        mgr = LocalModelManager(
            settings=settings,
            ram_gb_probe=lambda: 16.0,
            vram_gb_probe=lambda: 0.0,
            disk_free_gb_probe=lambda: 100.0,
            cpu_cores_probe=lambda: 8,
            is_laptop_probe=lambda: True,
            http_client=client,
        )
        # Monkeypatch find_ollama_binary to avoid probing local CLI
        mgr.find_ollama_binary = lambda: None  # type: ignore[method-assign]

        # Dry run must NOT modify settings or .env
        dry_res = await mgr.install_tier_pack(tier="laptop", env_path=env_file, dry_run=True)
        assert dry_res["env_updated"] is False
        assert settings.ollama_model == "llama3.1:8b"

        # HTTP 200 {"error": ...} must report FAILED and preserve existing settings/.env
        live_res = await mgr.install_tier_pack(tier="laptop", env_path=env_file, dry_run=False)
        assert all(r["status"] == "FAILED" for r in live_res["results"])
        assert live_res["env_updated"] is False
        assert live_res["active_primary_model"] == "llama3.1:8b"

    update_env_file(env_file, {"OLLAMA_MODEL": "qwen2.5:7b\nEVIL=1"})
    raw = env_file.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8")
    assert "OPENAI_API_KEY=keep-secret" in text
    assert "OLLAMA_MODEL=qwen2.5:7bEVIL=1" in text
    assert "\nEVIL=1\n" not in text


def test_winget_multiword_parser_and_supervisor_error_resilience(tmp_path) -> None:
    sample = (
        "Name                   Id                        Version  Available Source\n"
        "----------------------------------------------------------------------------\n"
        "Microsoft PowerToys    Microsoft.PowerToys       0.84.1   0.86.0    winget\n"
        "7-Zip 23.01 (x64)      7zip.7zip                 23.01    24.08     winget\n"
        "2 upgrades available.\n"
    )
    parsed = _parse_winget_upgrade_output(sample)
    assert len(parsed) == 2
    assert parsed[0]["name"] == "Microsoft PowerToys"
    assert parsed[0]["package_id"] == "Microsoft.PowerToys"
    assert parsed[1]["package_id"] == "7zip.7zip"

    # Supervisor URL punctuation & unexpected exception resilience
    cfg = Settings(
        llm_provider="heuristic",
        database_path=str(tmp_path / "sup.db"),
        vector_index_dir=str(tmp_path / "vec"),
        playbooks_dir=str(tmp_path / "pb"),
        vault_export_dir=str(tmp_path / "vault"),
        watched_inbox_dir=str(tmp_path / "inbox"),
        enable_background_daemons=False,
    )
    orch = SupervisorOrchestrator(settings=cfg)
    specs = orch._heuristic_decompose("t", "Check https://example.com/docs).", [])
    assert any(s.arguments.get("url") == "https://example.com/docs" for s in specs)

    async def boom_ainvoke(*args, **kwargs):
        raise RuntimeError("Graph crashed")

    orch._graph = type("BadGraph", (), {"ainvoke": boom_ainvoke})()
    failed_task = asyncio.run(orch.run_task("Trigger unexpected graph crash"))
    assert failed_task["status"] == "FAILED"
    assert "Graph crashed" in failed_task["summary"]["reason"]


def test_api_spa_path_traversal_and_packaging_setup_scripts(tmp_path) -> None:
    cfg = Settings(
        llm_provider="heuristic",
        database_path=str(tmp_path / "api_sec.db"),
        vector_index_dir=str(tmp_path / "vec"),
        playbooks_dir=str(tmp_path / "pb"),
        vault_export_dir=str(tmp_path / "vault"),
        watched_inbox_dir=str(tmp_path / "inbox"),
        enable_background_daemons=False,
    )
    app = create_app(settings=cfg)
    with TestClient(app) as client:
        # Unknown API route must NOT return SPA index.html
        missing_api = client.get("/api/nonexistent-endpoint")
        assert missing_api.status_code == 404

        # Invalid inbox filename rejected with HTTP 400
        bad_drop = client.post(
            "/api/watchers/inbox/drop",
            json={"filename": "../escape.txt", "content": "nope", "auto_scan": False},
        )
        assert bad_drop.status_code == 400

    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "[tool.setuptools.packages.find]" in pyproject
    assert 'include = ["agent_tasker*"]' in pyproject

    start_ps = (REPO_ROOT / "start.ps1").read_text(encoding="utf-8")
    install_ps = (REPO_ROOT / "install_models.ps1").read_text(encoding="utf-8")
    start_bat = (REPO_ROOT / "start.bat").read_text(encoding="utf-8")
    assert "Invoke-NativeCommand" in start_ps
    assert "agent_tasker.pth" in start_ps
    assert "index.html" in start_ps
    assert "Invoke-NativeCommand" in install_ps
    assert "BitConverter" in install_ps
    assert "Push-Location $PSScriptRoot" in install_ps
    assert "EXIT_CODE" in start_bat
