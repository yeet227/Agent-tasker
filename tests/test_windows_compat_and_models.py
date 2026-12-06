"""Tests for Windows 10 & 11 compatibility, multi-size AI model provisioning, and PowerShell 5.1 scripts."""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_tasker.api import create_app
from agent_tasker.config import Settings
from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.hitl import HITLGatekeeper
from agent_tasker.guardrails.restore_point import RestorePointManager
from agent_tasker.models.manager import (
    LocalModelManager,
    detect_windows_os_info,
    update_env_file,
)
from agent_tasker.tools.system_inspector import SystemInspectorService

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_windows_10_vs_windows_11_build_detection() -> None:
    """Build < 22000 identifies Windows 10; build >= 22000 identifies Windows 11."""
    win10 = detect_windows_os_info(
        "windows",
        host_system="Windows",
        host_version="10.0.19045",
        host_release="10",
        winget_path=None,
        choco_path="choco.exe",
    )
    assert win10["os_edition"] == "Windows 10"
    assert win10["os_build"] == 19045
    assert win10["is_windows10"] is True
    assert win10["is_windows11"] is False
    assert win10["pnputil_modern_flags"] is True
    assert win10["recommended_package_manager"] == "choco"

    # Legacy Windows 10 RTM (build 10240) uses legacy pnputil flags
    win10_rtm = detect_windows_os_info(
        "windows",
        host_system="Windows",
        host_version="10.0.10240",
        host_release="10",
    )
    assert win10_rtm["is_windows10"] is True
    assert win10_rtm["pnputil_modern_flags"] is False

    # Windows 11 (Python platform.release() often reports "10", version reports 10.0.22631)
    win11 = detect_windows_os_info(
        "windows",
        host_system="Windows",
        host_version="10.0.22631",
        host_release="10",
        winget_path="winget.exe",
    )
    assert win11["os_edition"] == "Windows 11"
    assert win11["os_build"] == 22631
    assert win11["is_windows11"] is True
    assert win11["is_windows10"] is False
    assert win11["recommended_package_manager"] == "winget"


def test_windows_10_package_choco_fallback_and_powershell_single_driver_json(tmp_path) -> None:
    """Verify Windows 10 missing winget falls back cleanly to choco/PowerShell and single-driver JSON parses."""
    settings = Settings(database_path=str(tmp_path / "win10.db"), target_os_profile="windows10")
    store = SQLiteStateStore(settings.ensure_db_dir())
    hitl = HITLGatekeeper(store=store, execution_mode="dry_run", os_profile="windows10")
    svc = SystemInspectorService(settings=settings, store=store, hitl=hitl)

    def mock_choco_runner(cmd: list[str], timeout: int = 12):
        assert cmd == ["choco", "outdated", "-r"]
        return 0, "git|2.46.2|2.47.1|false\npowertoys|0.84.1|0.86.0|false", ""

    pkg_res = svc.inspect_installed_packages(
        host_os_override="Windows",
        winget_available_override=False,
        choco_available_override=True,
        cmd_runner=mock_choco_runner,
    )
    assert pkg_res["native_manager"] == "choco"
    assert pkg_res["os_edition"] == "Windows 10"
    assert any(p["suggested_command"] == "choco upgrade git -y" for p in pkg_res["packages"])

    # Missing both winget and choco triggers PowerShell registry fallback + install hint
    def mock_ps_registry(cmd: list[str], timeout: int = 12):
        return 0, json.dumps({"DisplayName": "7-Zip 24.08", "DisplayVersion": "24.08"}), ""

    reg_res = svc.inspect_installed_packages(
        host_os_override="Windows",
        winget_available_override=False,
        choco_available_override=False,
        cmd_runner=mock_ps_registry,
    )
    assert reg_res["native_manager"] == "powershell_registry"
    assert reg_res["winget_install_hint"] is not None
    assert reg_res["packages"][0]["name"] == "7-Zip 24.08"

    # PowerShell 5.1 single-object JSON dict safety for drivers
    def mock_single_driver(cmd: list[str], timeout: int = 12):
        return (
            0,
            json.dumps(
                {
                    "DeviceName": "Intel(R) UHD Graphics 620",
                    "Manufacturer": "Intel Corporation",
                    "InfName": "oem12.inf",
                    "DriverVersion": "31.0.101.2125",
                    "IsSigned": True,
                }
            ),
            "",
        )

    drv_res = svc.inspect_device_drivers(host_os_override="Windows", cmd_runner=mock_single_driver)
    assert len(drv_res["drivers"]) == 1
    assert drv_res["drivers"][0]["device_name"] == "Intel(R) UHD Graphics 620"

    # Chocolatey restore-point rollback command generation
    rp_mgr = RestorePointManager(store=store, os_profile="windows10", execution_mode="dry_run")
    rp = rp_mgr.create_preflight_restore_point(
        approval_id="app-1",
        task_id="task-1",
        tool_name="stage_package_update",
        exact_command="choco upgrade git -y",
    )
    assert "choco uninstall git -y" in rp["rollback_command"]


@pytest.mark.parametrize(
    ("ram_gb", "vram_gb", "is_laptop", "expected_tier", "expected_primary"),
    [
        (4.0, 0.0, True, "ultra_light", "qwen2.5:1.5b"),
        (16.0, 0.0, True, "laptop", "llama3.2:3b"),
        (16.0, 8.0, False, "desktop", "llama3.1:8b"),
        (32.0, 16.0, False, "workstation", "qwen2.5:14b"),
        (64.0, 24.0, False, "enthusiast", "qwen2.5:32b"),
    ],
)
def test_hardware_tier_classification_laptops_to_desktops(
    tmp_path,
    ram_gb: float,
    vram_gb: float,
    is_laptop: bool,
    expected_tier: str,
    expected_primary: str,
) -> None:
    """Verify automatic multi-size model tier selection across laptops, desktops, and high-VRAM GPUs."""
    settings = Settings(database_path=str(tmp_path / "hw.db"))
    mgr = LocalModelManager(
        settings=settings,
        ram_gb_probe=lambda: ram_gb,
        vram_gb_probe=lambda: vram_gb,
        disk_free_gb_probe=lambda: 200.0,
        cpu_cores_probe=lambda: 8,
        is_laptop_probe=lambda: is_laptop,
    )
    hw = mgr.detect_hardware_profile()
    plan = mgr.build_install_plan(tier="auto", mode="pack", hardware=hw)
    assert hw["recommended_tier"] == expected_tier
    assert plan["resolved_tier"] == expected_tier
    assert plan["primary_model"] == expected_primary
    assert len(plan["models_to_install"]) >= 2  # Multi-size pack includes primary + fast model


def test_all_sizes_pack_and_disk_space_safety_guard(tmp_path) -> None:
    """Verify all_sizes excludes 32B XL on 16GB/8GB systems and disk guard prevents SSD overflow."""
    settings = Settings(database_path=str(tmp_path / "disk.db"))
    # Low-disk laptop (only 5.5 GB free -> 3.0 GB usable after 2.5 GB headroom)
    tight_mgr = LocalModelManager(
        settings=settings,
        ram_gb_probe=lambda: 16.0,
        vram_gb_probe=lambda: 8.0,
        disk_free_gb_probe=lambda: 5.5,
        cpu_cores_probe=lambda: 8,
        is_laptop_probe=lambda: False,
    )
    tight_plan = tight_mgr.build_install_plan(tier="desktop", mode="pack")
    assert tight_plan["disk_constrained"] is True
    assert tight_plan["total_download_gb"] <= 3.0
    assert len(tight_plan["models_to_install"]) >= 1

    # all_sizes on mid-range desktop (16 GB RAM, 8 GB VRAM) omits 32B XL automatically
    mid_mgr = LocalModelManager(
        settings=settings,
        ram_gb_probe=lambda: 16.0,
        vram_gb_probe=lambda: 8.0,
        disk_free_gb_probe=lambda: 200.0,
        cpu_cores_probe=lambda: 8,
        is_laptop_probe=lambda: False,
    )
    all_plan = mid_mgr.build_install_plan(tier="all_sizes", mode="pack")
    assert "qwen2.5:32b" not in all_plan["models_to_install"]
    assert "llama3.2:3b" in all_plan["models_to_install"]
    assert "llama3.1:8b" in all_plan["models_to_install"]
    assert all_plan["primary_model"] == "llama3.1:8b"
    assert all_plan["fast_model"] == "llama3.2:3b"
    assert all_plan["primary_model"] != all_plan["fast_model"]
    assert len(all_plan["notes"]) >= 1


@pytest.mark.asyncio
async def test_automated_ollama_pull_and_env_update(tmp_path) -> None:
    """Verify LocalModelManager pulls missing multi-size models and safely updates .env preserving secrets."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# User config\nOPENAI_API_KEY=keep-me-intact\nOLLAMA_MODEL=old-model\n",
        encoding="utf-8",
    )
    pulled_models: list[str] = []

    def ollama_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:1.5b"}]})
        if request.url.path == "/api/pull":
            body = json.loads(request.content.decode("utf-8"))
            pulled_models.append(body["name"])
            return httpx.Response(200, json={"status": "success"})
        return httpx.Response(404)

    settings = Settings(database_path=str(tmp_path / "models.db"))
    store = SQLiteStateStore(settings.ensure_db_dir())
    async with httpx.AsyncClient(transport=httpx.MockTransport(ollama_handler)) as client:
        mgr = LocalModelManager(
            settings=settings,
            store=store,
            ram_gb_probe=lambda: 16.0,
            vram_gb_probe=lambda: 0.0,
            disk_free_gb_probe=lambda: 120.0,
            cpu_cores_probe=lambda: 8,
            is_laptop_probe=lambda: True,
            http_client=client,
        )
        result = await mgr.install_tier_pack(
            tier="auto", mode="pack", update_env=True, env_path=env_file, dry_run=False
        )

    assert result["plan"]["resolved_tier"] == "laptop"
    assert "qwen2.5:1.5b" not in pulled_models  # Already installed!
    assert "llama3.2:3b" in pulled_models
    assert "phi3:mini" in pulled_models
    assert result["active_primary_model"] == "llama3.2:3b"
    assert result["active_fast_model"] == "qwen2.5:1.5b"

    env_text = env_file.read_text(encoding="utf-8")
    assert "OPENAI_API_KEY=keep-me-intact" in env_text
    assert "OLLAMA_MODEL=llama3.2:3b" in env_text
    assert "OLLAMA_FAST_MODEL=qwen2.5:1.5b" in env_text
    assert "MODEL_TIER=laptop" in env_text

    # Also test standalone update_env_file helper
    update_env_file(env_file, {"CUSTOM_NEW_KEY": "ok"})
    assert "CUSTOM_NEW_KEY=ok" in env_file.read_text(encoding="utf-8")


def test_models_api_endpoints(tmp_path) -> None:
    """Verify /api/models/hardware, /api/models/catalog, /api/models/auto-install (dry_run), and /api/models/select."""
    settings = Settings(
        database_path=str(tmp_path / "api_models.db"),
        target_os_profile="windows10",
        enable_background_daemons=False,
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        hw_res = client.get("/api/models/hardware")
        assert hw_res.status_code == 200
        assert hw_res.json()["hardware"]["os_info"]["is_windows10"] is True

        cat_res = client.get("/api/models/catalog")
        assert cat_res.status_code == 200
        assert len(cat_res.json()["catalog"]) >= 10

        plan_res = client.get("/api/models/plan?tier=desktop&mode=pack")
        assert plan_res.status_code == 200
        assert plan_res.json()["plan"]["resolved_tier"] == "desktop"
        assert plan_res.json()["plan"]["primary_model"] == "llama3.1:8b"

        dry_res = client.post(
            "/api/models/auto-install",
            json={"tier": "laptop", "mode": "pack", "dry_run": True, "update_env": False},
        )
        assert dry_res.status_code == 200
        assert dry_res.json()["plan"]["resolved_tier"] == "laptop"
        assert all(r["status"] == "DRY_RUN_PLANNED" for r in dry_res.json()["results"])

        sel_res = client.post(
            "/api/models/select",
            json={"primary_model": "qwen2.5:7b", "fast_model": "qwen2.5:1.5b", "update_env": False},
        )
        assert sel_res.status_code == 200
        assert sel_res.json()["active_primary_model"] == "qwen2.5:7b"
        assert sel_res.json()["active_fast_model"] == "qwen2.5:1.5b"


@pytest.mark.parametrize("script_name", ["start.ps1", "install_models.ps1"])
def test_powershell_scripts_win10_ps51_compatibility(script_name: str) -> None:
    """Static check ensuring start.ps1 and install_models.ps1 work cleanly on Windows 10 PowerShell 5.1."""
    text = (REPO_ROOT / script_name).read_text(encoding="utf-8")

    # 1. Must enable TLS 1.2 for Windows 10 PowerShell 5.1 HTTPS requests
    assert "SecurityProtocolType]::Tls12" in text
    # 2. Must distinguish Windows 10 vs Windows 11 using build 22000
    assert "22000" in text
    # 3. Must avoid PowerShell 7-only operators (??, &&, ||, -AsHashtable)
    assert "??" not in text
    assert "-AsHashtable" not in text
    assert not re.search(r"(?m)^[^#]*(&&|\|\|)", text)
    # 4. Balanced braces and parentheses
    assert text.count("{") == text.count("}")
    assert text.count("(") == text.count(")")


def test_start_scripts_cover_store_stub_and_ollama_fallbacks() -> None:
    start_ps = (REPO_ROOT / "start.ps1").read_text(encoding="utf-8")
    install_ps = (REPO_ROOT / "install_models.ps1").read_text(encoding="utf-8")
    start_bat = (REPO_ROOT / "start.bat").read_text(encoding="utf-8")

    assert "WindowsApps" in start_ps
    assert "install_models.ps1" in start_ps
    assert "CurrentBuildNumber" in start_ps
    assert "CurrentBuildNumber" in install_ps
    assert "UTF8Encoding($false)" in start_ps
    assert "Push-Location $PSScriptRoot" in start_ps
    assert "OllamaSetup.exe" in install_ps
    assert "choco" in install_ps and "winget" in install_ps
    assert "HardwareInformation.qwMemorySize" in install_ps
    assert "WindowsPowerShell\\v1.0\\powershell.exe" in start_bat
    assert "%*" in start_bat
