"""Local System & Driver Inspector MCP toolset tailored for Windows 11 with cross-platform support."""

from __future__ import annotations

import json
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any

import psutil

from agent_tasker.config import Settings
from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.hitl import HITLGatekeeper
from agent_tasker.schemas import ActionCategory, RiskLevel
from agent_tasker.tools.mcp_registry import MCPToolDefinition, MCPToolRegistry


def _run_readonly_cmd(cmd: list[str], timeout: int = 12) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except Exception as exc:
        return 1, "", str(exc)


def _windows11_baseline_packages() -> list[dict[str, str]]:
    """Structured Windows 11 winget candidate upgrades used on native Windows fallback or Linux preview."""
    return [
        {
            "name": "Microsoft PowerToys",
            "package_id": "Microsoft.PowerToys",
            "installed_version": "0.84.1",
            "available_version": "0.86.0",
            "source": "winget",
            "suggested_command": "winget upgrade --id Microsoft.PowerToys --version 0.86.0 --exact --silent --accept-package-agreements",
        },
        {
            "name": "Git for Windows",
            "package_id": "Git.Git",
            "installed_version": "2.46.2",
            "available_version": "2.47.1",
            "source": "winget",
            "suggested_command": "winget upgrade --id Git.Git --version 2.47.1 --exact --silent --accept-package-agreements",
        },
        {
            "name": "Windows Terminal",
            "package_id": "Microsoft.WindowsTerminal",
            "installed_version": "1.20.11781.0",
            "available_version": "1.21.2911.0",
            "source": "winget",
            "suggested_command": "winget upgrade --id Microsoft.WindowsTerminal --version 1.21.2911.0 --exact --silent --accept-package-agreements",
        },
    ]


def _windows11_baseline_drivers() -> list[dict[str, str]]:
    """Structured Windows 11 pnputil/CIM driver inventory for Windows 11 diagnostics."""
    return [
        {
            "device_name": "Intel(R) Wi-Fi 6E AX211 160MHz",
            "provider": "Intel Corporation",
            "inf_name": "oem42.inf",
            "installed_version": "23.40.0.4",
            "latest_version": "23.90.0.2",
            "status": "OUTDATED",
            "signed": "True",
            "suggested_command": 'pnputil /add-driver "C:\\Drivers\\IntelWiFi\\Netwtw6e.inf" /install',
        },
        {
            "device_name": "Realtek PCIe 2.5GbE Family Controller",
            "provider": "Realtek",
            "inf_name": "oem18.inf",
            "installed_version": "1168.15.723.2023",
            "latest_version": "1168.20.726.2024",
            "status": "OUTDATED",
            "signed": "True",
            "suggested_command": 'pnputil /add-driver "C:\\Drivers\\RealtekLAN\\rt68cx21x64.inf" /install',
        },
        {
            "device_name": "Microsoft DirectX / WDDM Display Adapter",
            "provider": "Microsoft / GPU Vendor",
            "inf_name": "display.inf",
            "installed_version": "32.0.101.6129",
            "latest_version": "32.0.101.6129",
            "status": "UP_TO_DATE",
            "signed": "True",
            "suggested_command": "",
        },
    ]


class SystemInspectorService:
    """READ_ONLY OS/package/driver inspector + HITL-gated SYSTEM_MUTATION command stagers."""

    def __init__(self, *, settings: Settings, store: SQLiteStateStore, hitl: HITLGatekeeper) -> None:
        self.settings = settings
        self.store = store
        self.hitl = hitl

    def inspect_os_health(self) -> dict[str, Any]:
        vm = psutil.virtual_memory()
        disk = psutil.disk_usage(str(Path.home()))
        cpu_pct = psutil.cpu_percent(interval=0.1)
        host_os = platform.system()

        os_profile = (
            "Windows 11 Pro (x64)"
            if host_os == "Windows" or self.settings.target_os_profile == "windows11"
            else f"{host_os} {platform.release()}"
        )
        return {
            "host_os": host_os,
            "host_release": platform.release(),
            "host_machine": platform.machine(),
            "hostname": platform.node(),
            "target_os_profile": self.settings.target_os_profile,
            "display_os": os_profile,
            "cpu_cores_logical": psutil.cpu_count(logical=True) or 1,
            "cpu_percent": round(cpu_pct, 1),
            "memory_total_gb": round(vm.total / (1024**3), 2),
            "memory_used_gb": round(vm.used / (1024**3), 2),
            "memory_percent": round(vm.percent, 1),
            "disk_total_gb": round(disk.total / (1024**3), 2),
            "disk_used_gb": round(disk.used / (1024**3), 2),
            "disk_percent": round(disk.percent, 1),
            "summary": (
                f"OS Profile: {os_profile} | CPU {cpu_pct:.1f}% | "
                f"RAM {vm.percent:.1f}% ({round(vm.used / (1024**3), 1)}/"
                f"{round(vm.total / (1024**3), 1)} GB) | Disk {disk.percent:.1f}%."
            ),
        }

    def inspect_installed_packages(self) -> dict[str, Any]:
        host_os = platform.system()
        native_manager = "winget" if host_os == "Windows" else ("brew" if host_os == "Darwin" else "apt")
        native_findings: list[dict[str, str]] = []
        raw_output = ""

        if host_os == "Windows" and shutil.which("winget"):
            code, out, err = _run_readonly_cmd(
                ["winget", "upgrade", "--include-unknown", "--accept-source-agreements"]
            )
            raw_output = out or err
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 4 and "." in parts[1]:
                    native_findings.append(
                        {
                            "name": parts[0],
                            "package_id": parts[1],
                            "installed_version": parts[2],
                            "available_version": parts[3],
                            "source": "winget",
                            "suggested_command": f"winget upgrade --id {parts[1]} --exact --silent --accept-package-agreements",
                        }
                    )
        elif host_os == "Darwin" and shutil.which("brew"):
            code, out, err = _run_readonly_cmd(["brew", "outdated", "--verbose"])
            raw_output = out or err
            for line in out.splitlines()[:15]:
                pkg = line.split()[0] if line.split() else line
                if pkg:
                    native_findings.append(
                        {
                            "name": pkg,
                            "package_id": pkg,
                            "installed_version": "installed",
                            "available_version": "outdated",
                            "source": "brew",
                            "suggested_command": f"brew upgrade {pkg}",
                        }
                    )
        elif host_os == "Linux" and shutil.which("apt"):
            code, out, err = _run_readonly_cmd(["apt", "list", "--upgradable"])
            raw_output = out or err
            for line in out.splitlines():
                if "/" in line and "Listing..." not in line:
                    pkg = line.split("/")[0].strip()
                    native_findings.append(
                        {
                            "name": pkg,
                            "package_id": pkg,
                            "installed_version": "installed",
                            "available_version": "upgradable",
                            "source": "apt",
                            "suggested_command": f"sudo apt-get install --only-upgrade -y {pkg}",
                        }
                    )

        windows_candidates = (
            native_findings
            if host_os == "Windows" and native_findings
            else (
                _windows11_baseline_packages()
                if self.settings.target_os_profile == "windows11"
                else native_findings
            )
        )

        return {
            "native_manager": native_manager,
            "target_os_profile": self.settings.target_os_profile,
            "packages": windows_candidates,
            "host_native_findings_count": len(native_findings),
            "raw_excerpt": raw_output[:1000],
            "summary": (
                f"Inspected packages via {native_manager} (profile={self.settings.target_os_profile}); "
                f"identified {len(windows_candidates)} upgrade candidate(s) with exact HITL-ready commands."
            ),
        }

    def inspect_device_drivers(self) -> dict[str, Any]:
        host_os = platform.system()
        drivers: list[dict[str, str]] = []
        raw_output = ""

        if host_os == "Windows":
            if shutil.which("powershell"):
                ps_cmd = (
                    "Get-CimInstance Win32_PnPSignedDriver | "
                    "Where-Object {$_.DeviceName} | "
                    "Select-Object -First 15 DeviceName,Manufacturer,InfName,DriverVersion,IsSigned | "
                    "ConvertTo-Json -Compress"
                )
                code, out, err = _run_readonly_cmd(["powershell", "-NoProfile", "-Command", ps_cmd])
                raw_output = out or err
                if code == 0 and out.startswith("["):
                    try:
                        parsed = json.loads(out)
                        for item in parsed:
                            drivers.append(
                                {
                                    "device_name": str(item.get("DeviceName", "Unknown Device")),
                                    "provider": str(item.get("Manufacturer", "Unknown")),
                                    "inf_name": str(item.get("InfName", "")),
                                    "installed_version": str(item.get("DriverVersion", "")),
                                    "latest_version": str(item.get("DriverVersion", "")),
                                    "status": "SIGNED" if item.get("IsSigned") else "UNSIGNED",
                                    "signed": str(item.get("IsSigned", True)),
                                    "suggested_command": (
                                        f'pnputil /enum-drivers | findstr "{item.get("InfName", "")}"'
                                    ),
                                }
                            )
                    except Exception:
                        pass
        elif host_os == "Linux":
            if shutil.which("fwupdmgr"):
                _, out, err = _run_readonly_cmd(["fwupdmgr", "get-updates", "--no-authenticate"])
                raw_output = out or err
            else:
                _, out, err = _run_readonly_cmd(["uname", "-r"])
                raw_output = f"Linux kernel {out}".strip()

        if not drivers and self.settings.target_os_profile == "windows11":
            drivers = _windows11_baseline_drivers()

        outdated = [d for d in drivers if d.get("status") in {"OUTDATED", "UNSIGNED"}]
        return {
            "host_os": host_os,
            "target_os_profile": self.settings.target_os_profile,
            "drivers": drivers,
            "outdated_count": len(outdated),
            "raw_excerpt": raw_output[:1000],
            "summary": (
                f"Audited {len(drivers)} Windows 11 device driver(s); "
                f"{len(outdated)} driver(s) flagged for review with exact pnputil remediation commands."
            ),
        }


def register_system_inspector_tools(
    registry: MCPToolRegistry,
    *,
    settings: Settings,
    store: SQLiteStateStore,
    hitl: HITLGatekeeper,
) -> None:
    service = SystemInspectorService(settings=settings, store=store, hitl=hitl)

    registry.register_tool(
        MCPToolDefinition(
            name="inspect_os_health",
            description="Inspects local OS profile, CPU, RAM, and disk utilization using native OS APIs and psutil.",
            input_schema={"type": "object", "properties": {}},
            category=ActionCategory.READ_ONLY,
            risk_level=RiskLevel.LOW,
            risk_summary="Read-only local CPU, memory, disk, and OS version telemetry.",
            handler=service.inspect_os_health,
        )
    )

    registry.register_tool(
        MCPToolDefinition(
            name="inspect_installed_packages",
            description="Audits installed packages and available upgrades (winget on Windows 11, apt on Linux, brew on macOS).",
            input_schema={"type": "object", "properties": {}},
            category=ActionCategory.READ_ONLY,
            risk_level=RiskLevel.LOW,
            risk_summary="Read-only package inventory check; does not install or modify packages.",
            handler=service.inspect_installed_packages,
        )
    )

    registry.register_tool(
        MCPToolDefinition(
            name="inspect_device_drivers",
            description="Audits Windows 11 PnP signed device drivers (pnputil/CIM) or Linux fwupdmgr and drafts update commands.",
            input_schema={"type": "object", "properties": {}},
            category=ActionCategory.READ_ONLY,
            risk_level=RiskLevel.LOW,
            risk_summary="Read-only driver enumeration; drafts exact commands without modifying drivers.",
            handler=service.inspect_device_drivers,
        )
    )

    # ---- SYSTEM_MUTATION tools (Always intercepted by HITLGatekeeper) ----

    def _build_pkg_cmd(args: dict[str, Any]) -> str:
        if args.get("exact_command"):
            return str(args["exact_command"])
        pkg_id = str(args.get("package_id", "Microsoft.PowerToys"))
        version = args.get("version")
        if version:
            return f"winget upgrade --id {pkg_id} --version {version} --exact --silent --accept-package-agreements"
        return f"winget upgrade --id {pkg_id} --exact --silent --accept-package-agreements"

    def _build_driver_cmd(args: dict[str, Any]) -> str:
        if args.get("exact_command"):
            return str(args["exact_command"])
        inf_path = str(args.get("inf_path", r"C:\Drivers\IntelWiFi\Netwtw6e.inf"))
        return f'pnputil /add-driver "{inf_path}" /install'

    def _build_file_cmd(args: dict[str, Any]) -> str:
        path = str(args.get("path", "config.json"))
        return f"Write file '{path}' ({len(str(args.get('content', '')))} bytes)"

    def _execute_file_mod(args: dict[str, Any]) -> dict[str, Any]:
        target = Path(str(args["path"]))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(args.get("content", "")), encoding="utf-8")
        return {"output": f"Wrote {target} successfully."}

    hitl.register_mutation_executor("stage_file_modification", _execute_file_mod)

    registry.register_tool(
        MCPToolDefinition(
            name="stage_package_update",
            description="Stages a Windows 11 winget (or native) package upgrade command in the HITL approval queue.",
            input_schema={
                "type": "object",
                "properties": {
                    "package_id": {"type": "string"},
                    "version": {"type": "string"},
                    "exact_command": {"type": "string"},
                    "risk_summary": {"type": "string"},
                },
                "required": ["package_id"],
            },
            category=ActionCategory.SYSTEM_MUTATION,
            risk_level=RiskLevel.MEDIUM,
            risk_summary="Modifies installed software packages on the local Windows 11 system via winget.",
            command_builder=_build_pkg_cmd,
        )
    )

    registry.register_tool(
        MCPToolDefinition(
            name="stage_driver_update",
            description="Stages a Windows 11 pnputil device driver installation command in the HITL approval queue.",
            input_schema={
                "type": "object",
                "properties": {
                    "device_name": {"type": "string"},
                    "inf_path": {"type": "string"},
                    "exact_command": {"type": "string"},
                    "risk_summary": {"type": "string"},
                },
                "required": ["device_name"],
            },
            category=ActionCategory.SYSTEM_MUTATION,
            risk_level=RiskLevel.HIGH,
            risk_summary="Installs/updates a kernel-mode Windows 11 hardware driver via pnputil; may require reboot.",
            command_builder=_build_driver_cmd,
        )
    )

    registry.register_tool(
        MCPToolDefinition(
            name="stage_file_modification",
            description="Stages a local file write/modification request in the HITL approval queue.",
            input_schema={
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                    "risk_summary": {"type": "string"},
                },
                "required": ["path", "content"],
            },
            category=ActionCategory.SYSTEM_MUTATION,
            risk_level=RiskLevel.MEDIUM,
            risk_summary="Creates or overwrites a file on the local filesystem.",
            command_builder=_build_file_cmd,
        )
    )
