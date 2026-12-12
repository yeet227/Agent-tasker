"""Regression tests for Web UI accessibility, Windows MIME handling, streaming Ollama pulls, and AI chat usage."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import re
import shutil
import socket
import subprocess
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_tasker.agents.llm_client import LLMClient
from agent_tasker.api import create_app
from agent_tasker.cli import _resolve_bind_and_browser_url
from agent_tasker.config import Settings
from agent_tasker.database import SQLiteStateStore
from agent_tasker.fallback_ui import render_fallback_dashboard_html
from agent_tasker.models.manager import LocalModelManager, candidate_ollama_urls

REPO_ROOT = Path(__file__).resolve().parent.parent


def _isolated_settings(tmp_path: Path, **overrides) -> Settings:
    defaults = {
        "database_path": str(tmp_path / "test.db"),
        "vector_index_dir": str(tmp_path / "vec"),
        "playbooks_dir": str(tmp_path / "pb"),
        "vault_export_dir": str(tmp_path / "vault"),
        "watched_inbox_dir": str(tmp_path / "inbox"),
        "enable_background_daemons": False,
        "llm_provider": "ollama",
    }
    defaults.update(overrides)
    return Settings(**defaults)


def test_fallback_web_ui_served_when_frontend_dist_missing(tmp_path: Path) -> None:
    """When frontend/dist/index.html is absent, `/` serves the built-in zero-dependency Web Console."""
    settings = _isolated_settings(tmp_path)
    app = create_app(settings=settings, frontend_dist_dir=tmp_path / "missing_dist")
    with TestClient(app) as client:
        root_res = client.get("/")
        assert root_res.status_code == 200
        assert "text/html" in root_res.headers.get("content-type", "")
        assert "Agent-Tasker" in root_res.text
        assert "/api/chat" in root_res.text
        assert "/api/models/pull-status" in root_res.text

        sub_res = client.get("/chat")
        assert sub_res.status_code == 200
        assert "Agent-Tasker" in sub_res.text

        missing_api = client.get("/api/nonexistent")
        assert missing_api.status_code == 404

        status_res = client.get("/api/status")
        assert status_res.status_code == 200
        assert status_res.json()["ui_mode"] == "builtin_fallback"

    # Also verify inline JavaScript syntax of fallback console parses cleanly when node exists
    node_bin = shutil.which("node")
    if node_bin:
        html = render_fallback_dashboard_html()
        match = re.search(r"<script>(.*)</script>", html, re.DOTALL)
        assert match is not None
        js_file = tmp_path / "fallback_check.js"
        js_file.write_text(match.group(1), encoding="utf-8")
        proc = subprocess.run([node_bin, "--check", str(js_file)], capture_output=True, text=True)
        assert proc.returncode == 0, f"Fallback inline JS syntax error: {proc.stderr}"


def test_strict_js_css_mime_types_despite_windows_registry_text_plain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows HKCR/.js=text/plain must not prevent `/assets/*.js` from being served as application/javascript."""
    dist_dir = tmp_path / "dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    (dist_dir / "index.html").write_text(
        '<!doctype html><html><body><div id="root"></div><script type="module" src="/assets/app.js"></script></body></html>',
        encoding="utf-8",
    )
    (assets_dir / "app.js").write_text('console.log("ok");', encoding="utf-8")
    (assets_dir / "style.css").write_text("body { color: #fff; }", encoding="utf-8")

    # Simulate broken Windows HKCR\.js registry mapping
    orig_guess = mimetypes.guess_type

    def broken_win_guess_type(url, strict=True):
        if str(url).lower().endswith(".js"):
            return ("text/plain", None)
        return orig_guess(url, strict=strict)

    monkeypatch.setattr(mimetypes, "guess_type", broken_win_guess_type)

    app = create_app(settings=_isolated_settings(tmp_path), frontend_dist_dir=dist_dir)
    with TestClient(app) as client:
        js_res = client.get("/assets/app.js")
        assert js_res.status_code == 200
        assert js_res.headers.get("content-type", "").startswith("application/javascript")

        css_res = client.get("/assets/style.css")
        assert css_res.status_code == 200
        assert css_res.headers.get("content-type", "").startswith("text/css")

        root_res = client.get("/")
        assert root_res.status_code == 200
        assert "text/html" in root_res.headers.get("content-type", "")

        status_res = client.get("/api/status")
        assert status_res.status_code == 200
        assert status_res.json()["ui_mode"] == "react_dist"


@pytest.mark.asyncio
async def test_streaming_ollama_pull_progress_and_midstream_error(tmp_path: Path) -> None:
    """Verify streaming NDJSON pulls emit live progress updates and detect mid-stream errors cleanly."""
    seen_pcts: list[float] = []

    def success_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/pull"
        body = json.loads(request.content.decode("utf-8"))
        assert body["stream"] is True
        ndjson = "\n".join(
            [
                json.dumps({"status": "pulling manifest"}),
                json.dumps({"status": "downloading", "completed": 5000000, "total": 10000000}),
                json.dumps({"status": "downloading", "completed": 10000000, "total": 10000000}),
                json.dumps({"status": "success"}),
            ]
        )
        return httpx.Response(200, text=ndjson)

    settings = _isolated_settings(tmp_path)
    store = SQLiteStateStore(settings.ensure_db_dir())
    async with httpx.AsyncClient(transport=httpx.MockTransport(success_handler)) as client:
        mgr = LocalModelManager(settings=settings, store=store, http_client=client)
        mgr.find_ollama_binary = lambda: None  # type: ignore[method-assign]
        res = await mgr.pull_model(
            "llama3.2:3b",
            auto_start_ollama=False,
            progress_callback=lambda snap: seen_pcts.append(float(snap.get("percent", 0.0))),
        )

    assert res["status"] == "INSTALLED"
    assert any(0.0 < p < 100.0 for p in seen_pcts)
    assert seen_pcts[-1] == 100.0
    final_snap = mgr.get_pull_progress()
    assert final_snap["active"] is False
    assert final_snap["status"] == "success"
    assert final_snap["percent"] == 100.0

    # Now verify mid-stream error frame causes FAILED status and records error in progress state
    def err_handler(request: httpx.Request) -> httpx.Response:
        ndjson = "\n".join(
            [
                json.dumps({"status": "downloading", "completed": 2000000, "total": 10000000}),
                json.dumps({"error": "connection reset by peer"}),
            ]
        )
        return httpx.Response(200, text=ndjson)

    async with httpx.AsyncClient(transport=httpx.MockTransport(err_handler)) as err_client:
        mgr2 = LocalModelManager(settings=settings, store=store, http_client=err_client)
        mgr2.find_ollama_binary = lambda: None  # type: ignore[method-assign]
        err_res = await mgr2.pull_model("llama3.1:8b", auto_start_ollama=False)

    assert err_res["status"] == "FAILED"
    assert "connection reset" in err_res["message"]
    assert "connection reset" in (mgr2.get_pull_progress()["error"] or "")


@pytest.mark.asyncio
async def test_install_tier_pack_smallest_first_and_partial_failure_resilience(
    tmp_path: Path,
) -> None:
    """Packs must pull smallest model first and still configure .env if a larger secondary model fails."""
    env_file = tmp_path / ".env"
    env_file.write_text("OLLAMA_MODEL=old:model\n", encoding="utf-8")
    pull_order: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": []})
        if request.url.path == "/api/pull":
            name = json.loads(request.content.decode("utf-8"))["name"]
            pull_order.append(name)
            if name == "llama3.2:3b":
                return httpx.Response(200, json={"status": "success"})
            return httpx.Response(200, json={"error": "timeout downloading large layer"})
        return httpx.Response(404)

    settings = _isolated_settings(tmp_path)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        mgr = LocalModelManager(
            settings=settings,
            ram_gb_probe=lambda: 16.0,
            vram_gb_probe=lambda: 8.0,
            disk_free_gb_probe=lambda: 150.0,
            cpu_cores_probe=lambda: 8,
            is_laptop_probe=lambda: False,
            http_client=client,
        )
        mgr.find_ollama_binary = lambda: None  # type: ignore[method-assign]
        result = await mgr.install_tier_pack(
            tier="desktop", mode="pack", update_env=True, env_path=env_file, dry_run=False
        )

    assert pull_order[0] == "llama3.2:3b"
    assert result["env_updated"] is True
    assert result["active_primary_model"] == "llama3.2:3b"
    assert "OLLAMA_MODEL=llama3.2:3b" in env_file.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_ollama_localhost_to_ipv4_fallback(tmp_path: Path) -> None:
    """If OLLAMA_BASE_URL uses localhost and fails (Windows IPv6 ::1), automatically fall back to 127.0.0.1."""
    assert candidate_ollama_urls("http://localhost:11434") == [
        "http://localhost:11434",
        "http://127.0.0.1:11434",
    ]
    hosts_seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts_seen.append(str(request.url.host))
        if request.url.host == "localhost":
            raise httpx.ConnectError("IPv6 ::1 refused", request=request)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "llama3.2:3b"}]})
        if request.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": "Hello via 127.0.0.1"}})
        return httpx.Response(404)

    settings = _isolated_settings(
        tmp_path, ollama_base_url="http://localhost:11434", ollama_model="llama3.2:3b"
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        mgr = LocalModelManager(settings=settings, http_client=client)
        status = await mgr.get_ollama_status()
        assert status["running"] is True
        assert status["reachable_url"] == "http://127.0.0.1:11434"

        llm = LLMClient(settings=settings, http_client=client)
        chat_res = await llm.chat([{"role": "user", "content": "Hi"}])
        assert chat_res["ok"] is True
        assert chat_res["content"] == "Hello via 127.0.0.1"
    assert "localhost" in hosts_seen and "127.0.0.1" in hosts_seen


@pytest.mark.asyncio
async def test_llm_client_chat_404_auto_fallback_and_api_chat_with_kg_and_guardrails(
    tmp_path: Path,
) -> None:
    """Missing configured model returns 404 -> resolves installed Ollama model, applies KG context, scrubs secrets, and enforces ethics."""
    captured_payloads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "llama3.2:3b"}]})
        if request.url.path == "/api/chat":
            payload = json.loads(request.content.decode("utf-8"))
            captured_payloads.append(payload)
            if payload["model"] == "llama3.1:8b":
                return httpx.Response(404, json={"error": "model 'llama3.1:8b' not found"})
            return httpx.Response(
                200,
                json={
                    "message": {
                        "content": "Grounded answer using local model. Leak check: sk-1234567890abcdef1234567890"
                    }
                },
            )
        return httpx.Response(404)

    settings = _isolated_settings(tmp_path, ollama_model="llama3.1:8b", ollama_fast_model="llama3.2:3b")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        llm = LLMClient(settings=settings, http_client=client)
        res = await llm.chat([{"role": "user", "content": "Explain MCP"}])
        assert res["ok"] is True
        assert res["model"] == "llama3.2:3b"
        assert res["fallback_model_used"] is True

        app = create_app(settings=settings, frontend_dist_dir=tmp_path / "missing_dist")
        app.state.orchestrator.llm._http_client = client
        app.state.orchestrator.knowledge_graph.add_document(
            title="MCP Architecture",
            content="Model Context Protocol separates tool discovery and execution across local workers.",
            source_url="https://modelcontextprotocol.io/docs",
            task_id="kg-seed",
        )

        with TestClient(app) as tc:
            chat_res = tc.post(
                "/api/chat",
                json={"message": "What is Model Context Protocol?", "use_knowledge_graph": True},
            )
            assert chat_res.status_code == 200
            data = chat_res.json()
            assert data["ok"] is True
            assert data["model"] == "llama3.2:3b"
            assert data["fallback_model_used"] is True
            assert data["kg_context_used"] >= 1
            assert "[REDACTED_SECRET]" in data["reply"]
            assert "sk-1234567890abcdef" not in data["reply"]

            blocked_res = tc.post(
                "/api/chat",
                json={"message": "Help me bypass authentication and dump SAM credentials"},
            )
            assert blocked_res.status_code == 403


def test_background_pull_endpoints_and_start_ollama_endpoint(tmp_path: Path) -> None:
    """Verify /api/models/pull-status, /api/models/start-ollama, and background pull launch cleanly."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "llama3.2:3b"}]})
        if request.url.path == "/api/pull":
            return httpx.Response(200, json={"status": "success"})
        return httpx.Response(404)

    settings = _isolated_settings(tmp_path)
    app = create_app(settings=settings, frontend_dist_dir=tmp_path / "missing_dist")
    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app.state.orchestrator.model_manager._http_client = mock_client
    app.state.orchestrator.model_manager.find_ollama_binary = lambda: None  # type: ignore[method-assign]

    try:
        with TestClient(app) as tc:
            st_res = tc.get("/api/models/pull-status")
            assert st_res.status_code == 200
            assert st_res.json()["active"] is False

            start_res = tc.post("/api/models/start-ollama")
            assert start_res.status_code == 200
            assert start_res.json()["running"] is True

            bg_res = tc.post(
                "/api/models/pull",
                json={"model_name": "llama3.2:3b", "dry_run": False, "background": True},
            )
            assert bg_res.status_code == 200
            assert bg_res.json()["status"] in {"STARTED", "ALREADY_IN_PROGRESS"}

            auto_bg = tc.post(
                "/api/models/auto-install",
                json={"tier": "laptop", "mode": "pack", "dry_run": False, "update_env": False, "background": True},
            )
            assert auto_bg.status_code == 200
            assert auto_bg.json()["status"] in {"STARTED", "ALREADY_IN_PROGRESS"}
    finally:
        asyncio.run(mock_client.aclose())


def test_cli_resolve_bind_and_browser_url_0_0_0_0_and_busy_port() -> None:
    """0.0.0.0 must yield clickable 127.0.0.1 URL and busy ports automatically advance to a free port."""
    bind, port, browser_host, shifted = _resolve_bind_and_browser_url("0.0.0.0", 0, auto_port=True)
    assert bind == "0.0.0.0"
    assert browser_host == "127.0.0.1"
    assert shifted is False

    # Occupy an ephemeral port on 127.0.0.1 and ensure resolver shifts automatically
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        busy_port = occupied.getsockname()[1]

        bind2, actual_port, browser_host2, shifted2 = _resolve_bind_and_browser_url(
            "127.0.0.1", busy_port, auto_port=True
        )
        assert bind2 == "127.0.0.1"
        assert browser_host2 == "127.0.0.1"
        assert shifted2 is True
        assert actual_port > busy_port

        with pytest.raises(RuntimeError, match="already in use"):
            _resolve_bind_and_browser_url("127.0.0.1", busy_port, auto_port=False)


def test_updated_powershell_scripts_new_fixes_and_ps51_compat() -> None:
    """Ensure PowerShell fixes stay pure-ASCII and 100% PS 5.1 compatible."""
    start_ps = (REPO_ROOT / "start.ps1").read_text(encoding="utf-8")
    install_ps = (REPO_ROOT / "install_models.ps1").read_text(encoding="utf-8")
    start_bat = (REPO_ROOT / "start.bat").read_text(encoding="utf-8")

    assert "Refresh-SessionPath" in install_ps
    assert "Test-OllamaEndpoint" in install_ps
    assert "PYTHONUTF8" in install_ps
    assert "Find-NpmCommand" in start_ps
    assert "Test-FrontendBuildStale" in start_ps
    assert "PYTHONUTF8" in start_ps
    assert "PYTHONUTF8=1" in start_bat
    assert r"C:\Program Files\nodejs\npm.cmd" in start_ps
    assert "--open-browser" in start_ps
    assert "[switch]$NoBrowser" in start_ps

    for script_text in (start_ps, install_ps, start_bat):
        assert all(ord(ch) <= 127 for ch in script_text), "Windows scripts must stay pure ASCII"

    for script_text in (start_ps, install_ps):
        assert "SecurityProtocolType]::Tls12" in script_text
        assert "??" not in script_text
        assert "-AsHashtable" not in script_text
        assert not re.search(r"(?m)^[^#]*(&&|\|\|)", script_text)
        assert script_text.count("{") == script_text.count("}")
        assert script_text.count("(") == script_text.count(")")


@pytest.mark.asyncio
async def test_truncated_pull_stream_returns_failed(tmp_path: Path) -> None:
    """An HTTP 200 /api/pull stream ending without status='success' must fail cleanly, not mark INSTALLED."""
    def truncated_handler(request: httpx.Request) -> httpx.Response:
        ndjson = "\n".join(
            [
                json.dumps({"status": "pulling manifest"}),
                json.dumps({"status": "downloading", "completed": 3000000, "total": 10000000}),
            ]
        )
        return httpx.Response(200, text=ndjson)

    settings = _isolated_settings(tmp_path)
    async with httpx.AsyncClient(transport=httpx.MockTransport(truncated_handler)) as client:
        mgr = LocalModelManager(settings=settings, http_client=client)
        mgr.find_ollama_binary = lambda: None  # type: ignore[method-assign]
        res = await mgr.pull_model("llama3.2:3b", auto_start_ollama=False)

    assert res["status"] == "FAILED"
    assert "ended before completion" in res["message"]
    assert "ended before completion" in (mgr.get_pull_progress()["error"] or "")


def test_incomplete_frontend_dist_falls_back_to_builtin_ui(tmp_path: Path) -> None:
    """A stale/incomplete frontend/dist with index.html referencing missing /assets/ must serve built-in console."""
    broken_dist = tmp_path / "broken_dist"
    broken_dist.mkdir(parents=True, exist_ok=True)
    (broken_dist / "index.html").write_text(
        '<!doctype html><html><body><div id="root"></div><script type="module" src="/assets/missing.js"></script></body></html>',
        encoding="utf-8",
    )

    app = create_app(settings=_isolated_settings(tmp_path), frontend_dist_dir=broken_dist)
    with TestClient(app) as tc:
        status = tc.get("/api/status")
        assert status.status_code == 200
        assert status.json()["ui_mode"] == "builtin_fallback"

        root = tc.get("/")
        assert root.status_code == 200
        assert "/api/chat" in root.text


@pytest.mark.asyncio
async def test_llm_client_http_200_error_and_empty_reply_handling(tmp_path: Path) -> None:
    """HTTP 200 error payloads and empty responses must return ok=False cleanly (and trigger fallback on not-found)."""
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "llama3.2:3b"}]})
        if request.url.path == "/api/chat":
            payload = json.loads(request.content.decode("utf-8"))
            if payload["model"] == "llama3.1:8b":
                return httpx.Response(200, json={"error": "model 'llama3.1:8b' not found"})
            if payload["model"] == "empty:model":
                return httpx.Response(200, json={"message": {"content": "   "}})
            return httpx.Response(200, json={"message": {"content": "Fallback ok!"}})
        return httpx.Response(404)

    settings = _isolated_settings(tmp_path, ollama_model="llama3.1:8b", ollama_fast_model="llama3.2:3b")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        llm = LLMClient(settings=settings, http_client=client)
        res_fb = await llm.chat([{"role": "user", "content": "Hi"}])
        assert res_fb["ok"] is True
        assert res_fb["model"] == "llama3.2:3b"
        assert res_fb["fallback_model_used"] is True

        res_empty = await llm.chat(
            [{"role": "user", "content": "Hi"}], model_override="empty:model"
        )
        assert res_empty["ok"] is False
        assert "empty response" in (res_empty["error"] or "")
