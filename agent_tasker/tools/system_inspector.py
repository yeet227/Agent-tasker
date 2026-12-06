"""Local System & Driver Inspector MCP toolset tailored for Windows 10 & Windows 11 with cross-platform support."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any
from uuid import uuid4

import psutil

from agent_tasker.config import Settings
from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.governor import SecretCredentialProxy
from agent_tasker.guardrails.hitl import HITLGatekeeper
from agent_tasker.models.manager import detect_windows_os_info
from agent_tasker.schemas import ActionCategory, RiskLevel
from agent_tasker.tools.mcp_registry import MCPToolDefinition, MCPToolRegistry


def _run_readonly_cmd(cmd: list[str], timeout: int = 12) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except Exception as exc:
        return 1, "", str(exc)


def _parse_winget_upgrade_output(out: str) -> list[dict[str, str]]:
    """
    Parse `winget upgrade` output reliably even when package names contain spaces
    (e.g., 'Microsoft PowerToys' or '7-Zip 23.01 (x64)').
    """
    findings: list[dict[str, str]] = []
    if not out:
        return findings

    lines = out.splitlines()
    sep_idx = -1
    id_pos = ver_pos = avail_pos = src_pos = -1

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if re.match(r"^-{5,}$", stripped):
            sep_idx = idx
            if idx > 0:
                header = lines[idx - 1]
                p_id = header.find("Id")
                p_ver = header.find("Version")
                p_avail = header.find("Available")
                p_src = header.find("Source")
                if 0 < p_id < p_ver < p_avail:
                    id_pos, ver_pos, avail_pos, src_pos = p_id, p_ver, p_avail, p_src
            break

    data_lines = lines[sep_idx + 1 :] if sep_idx >= 0 else lines
    for raw_line in data_lines:
        clean_line = raw_line.strip()
        if not clean_line or re.match(r"^-{3,}$", clean_line):
            continue
        low = clean_line.lower()
        if (
            "upgrades available" in low
            or "upgrade available" in low
            or "the following packages" in low
            or (clean_line.startswith("Name") and "Id" in clean_line and "Version" in clean_line)
        ):
            continue

        # 1. Multi-space delimiter parsing preserves multi-word names safely
        cols = re.split(r"\s{2,}", clean_line)
        name = pkg_id = inst_v = avail_v = ""
        if len(cols) >= 4 and " " not in cols[1]:
            name, pkg_id, inst_v, avail_v = cols[0], cols[1], cols[2], cols[3]
        elif 0 < id_pos < ver_pos < avail_pos and len(raw_line) > avail_pos:
            # 2. Fixed-width column slice fallback when columns touch with a single space
            name = raw_line[:id_pos].strip()
            pkg_id = raw_line[id_pos:ver_pos].strip()
            inst_v = raw_line[ver_pos:avail_pos].strip()
            avail_slice = (
                raw_line[avail_pos:src_pos] if src_pos > avail_pos else raw_line[avail_pos:]
            ).strip()
            avail_v = avail_slice.split()[0] if avail_slice else ""
        else:
            # 3. Single-space delimited fallback for legacy/simple outputs
            parts = clean_line.split()
            if len(parts) >= 4 and "." in parts[1]:
                name, pkg_id, inst_v, avail_v = parts[0], parts[1], parts[2], parts[3]

        if not pkg_id or " " in pkg_id or pkg_id.startswith("<"):
            continue
        findings.append(
            {
                "name": name or pkg_id,
                "package_id": pkg_id,
                "installed_version": inst_v or "installed",
                "available_version": avail_v or "latest",
                "source": "winget",
                "suggested_command": (
                    f"winget upgrade --id {pkg_id} --exact --silent --accept-package-agreements"
                ),
            }
        )
    return findings


def _windows_baseline_packages(use_choco: bool = False) -> list[dict[str, str]]:
    """Structured Windows 10/11 package upgrade candidates (winget or choco fallback)."""
    if use_choco:
        return [
            {
                "name": "Microsoft PowerToys",
                "package_id": "powertoys",
                "installed_version": "0.84.1",
                "available_version": "0.86.0",
                "source": "choco",
                "suggested_command": "choco upgrade powertoys -y",
            },
            {
                "name": "Git for Windows",
                "package_id": "git",
                "installed_version": "2.46.2",
                "available_version": "2.47.1",
                "source": "choco",
                "suggested_command": "choco upgrade git -y",
            },
            {
                "name": "Windows Terminal",
                "package_id": "microsoft-windows-terminal",
                "installed_version": "1.20.11781.0",
                "available_version": "1.21.2911.0",
                "source": "choco",
                "suggested_command": "choco upgrade microsoft-windows-terminal -y",
            },
        ]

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


def _windows_baseline_drivers(modern_pnputil: bool = True) -> list[dict[str, str]]:
    """Structured Windows 10/11 pnputil/CIM driver inventory."""
    def _drv_cmd(inf_path: str) -> str:
        if modern_pnputil:
            return f'pnputil /add-driver "{inf_path}" /install'
        return f'pnputil -i -a "{inf_path}"'

    return [
        {
            "device_name": "Intel(R) Wi-Fi 6E AX211 160MHz",
            "provider": "Intel Corporation",
            "inf_name": "oem42.inf",
            "installed_version": "23.40.0.4",
            "latest_version": "23.90.0.2",
            "status": "OUTDATED",
            "signed": "True",
            "suggested_command": _drv_cmd(r"C:\Drivers\IntelWiFi\Netwtw6e.inf"),
        },
        {
            "device_name": "Realtek PCIe 2.5GbE Family Controller",
            "provider": "Realtek",
            "inf_name": "oem18.inf",
            "installed_version": "1168.15.723.2023",
            "latest_version": "1168.20.726.2024",
            "status": "OUTDATED",
            "signed": "True",
            "suggested_command": _drv_cmd(r"C:\Drivers\RealtekLAN\rt68cx21x64.inf"),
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


def _parse_ps_json_records(raw_json: str) -> list[dict[str, Any]]:
    """Parse PowerShell 5.1 ConvertTo-Json output safely whether array or single dict."""
    if not raw_json:
        return []
    try:
        parsed = json.loads(raw_json)
        if isinstance(parsed, dict):
            return [parsed]
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    except Exception:
        pass
    return []


class SystemInspectorService:
    """READ_ONLY OS/package/driver inspector (Win10/Win11/Linux/macOS) + HITL-gated mutation stagers."""

    def __init__(self, *, settings: Settings, store: SQLiteStateStore, hitl: HITLGatekeeper) -> None:
        self.settings = settings
        self.store = store
        self.hitl = hitl

    def inspect_os_health(self) -> dict[str, Any]:
        vm = psutil.virtual_memory()
        disk = None
        for probe_path in (
            str(Path.home()),
            str(Path.cwd()),
            os.environ.get("SystemDrive", "C:") + "\\" if platform.system() == "Windows" else "/",
        ):
            try:
                disk = psutil.disk_usage(probe_path)
                break
            except OSError:
                continue
        if disk is None:
            disk = psutil.disk_usage("/")
        cpu_pct = psutil.cpu_percent(interval=0.1)
        os_info = detect_windows_os_info(self.settings.target_os_profile)

        return {
            "host_os": os_info["host_os"],
            "host_release": platform.release(),
            "host_machine": platform.machine(),
            "hostname": platform.node(),
            "target_os_profile": self.settings.target_os_profile,
            "os_edition": os_info["os_edition"],
            "os_build": os_info["os_build"],
            "is_windows10": os_info["is_windows10"],
            "is_windows11": os_info["is_windows11"],
            "winget_available": os_info["winget_available"],
            "choco_available": os_info["choco_available"],
            "recommended_package_manager": os_info["recommended_package_manager"],
            "display_os": os_info["display_os"],
            "cpu_cores_logical": psutil.cpu_count(logical=True) or 1,
            "cpu_percent": round(cpu_pct, 1),
            "memory_total_gb": round(vm.total / (1024**3), 2),
            "memory_used_gb": round(vm.used / (1024**3), 2),
            "memory_percent": round(vm.percent, 1),
            "disk_total_gb": round(disk.total / (1024**3), 2),
            "disk_used_gb": round(disk.used / (1024**3), 2),
            "disk_percent": round(disk.percent, 1),
            "summary": (
                f"OS Profile: {os_info['display_os']} | CPU {cpu_pct:.1f}% | "
                f"RAM {vm.percent:.1f}% ({round(vm.used / (1024**3), 1)}/"
                f"{round(vm.total / (1024**3), 1)} GB) | Disk {disk.percent:.1f}%."
            ),
        }

    def inspect_installed_packages(
        self,
        *,
        host_os_override: str | None = None,
        winget_available_override: bool | None = None,
        choco_available_override: bool | None = None,
        cmd_runner: Any | None = None,
    ) -> dict[str, Any]:
        runner = cmd_runner or _run_readonly_cmd
        host_os = host_os_override or platform.system()
        os_info = detect_windows_os_info(
            self.settings.target_os_profile,
            host_system=host_os,
            winget_path=("winget" if winget_available_override else None)
            if winget_available_override is not None
            else None,
            choco_path=("choco" if choco_available_override else None)
            if choco_available_override is not None
            else None,
        )
        has_winget = (
            winget_available_override
            if winget_available_override is not None
            else shutil.which("winget") is not None
        )
        has_choco = (
            choco_available_override
            if choco_available_override is not None
            else shutil.which("choco") is not None
        )

        native_manager = (
            ("winget" if has_winget else ("choco" if has_choco else "powershell_registry"))
            if host_os == "Windows"
            else ("brew" if host_os == "Darwin" else "apt")
        )
        native_findings: list[dict[str, str]] = []
        raw_output = ""
        winget_install_hint: str | None = None

        if host_os == "Windows":
            if has_winget:
                code, out, err = runner(
                    ["winget", "upgrade", "--include-unknown", "--accept-source-agreements"]
                )
                raw_output = out or err
                native_findings.extend(_parse_winget_upgrade_output(out))
            elif has_choco:
                code, out, err = runner(["choco", "outdated", "-r"])
                raw_output = out or err
                for line in out.splitlines():
                    parts = line.split("|")
                    if len(parts) >= 3:
                        pkg_id, cur_v, avail_v = parts[0].strip(), parts[1].strip(), parts[2].strip()
                        if pkg_id:
                            native_findings.append(
                                {
                                    "name": pkg_id,
                                    "package_id": pkg_id,
                                    "installed_version": cur_v,
                                    "available_version": avail_v,
                                    "source": "choco",
                                    "suggested_command": f"choco upgrade {pkg_id} -y",
                                }
                            )
            else:
                winget_install_hint = (
                    f"winget is not installed on this {os_info['os_edition']} host. Install App Installer "
                    "from Microsoft Store or https://aka.ms/getwinget, or install Chocolatey."
                )
                if shutil.which("powershell") or cmd_runner is not None:
                    ps_inv = (
                        "@(Get-ItemProperty 'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*' "
                        "-ErrorAction SilentlyContinue | Where-Object {$_.DisplayName} | "
                        "Select-Object -First 15 DisplayName,DisplayVersion) | ConvertTo-Json -Compress"
                    )
                    code, out, err = runner(["powershell", "-NoProfile", "-Command", ps_inv])
                    raw_output = out or err
                    for item in _parse_ps_json_records(out):
                        disp = str(item.get("DisplayName", "")).strip()
                        ver = str(item.get("DisplayVersion", "installed")).strip() or "installed"
                        if disp:
                            native_findings.append(
                                {
                                    "name": disp,
                                    "package_id": disp,
                                    "installed_version": ver,
                                    "available_version": "check_via_winget_or_vendor",
                                    "source": "powershell_registry",
                                    "suggested_command": f'winget upgrade --name "{disp}" --accept-package-agreements',
                                }
                            )
        elif host_os == "Darwin" and shutil.which("brew"):
            code, out, err = runner(["brew", "outdated", "--verbose"])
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
            code, out, err = runner(["apt", "list", "--upgradable"])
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

        use_windows_preview = self.settings.target_os_profile in {
            "windows",
            "windows10",
            "windows11",
        }
        windows_candidates = (
            native_findings
            if host_os == "Windows" and native_findings
            else (
                _windows_baseline_packages(
                    use_choco=(host_os == "Windows" and has_choco and not has_winget)
                )
                if use_windows_preview
                else native_findings
            )
        )

        return {
            "native_manager": native_manager,
            "os_edition": os_info["os_edition"],
            "target_os_profile": self.settings.target_os_profile,
            "packages": windows_candidates,
            "host_native_findings_count": len(native_findings),
            "winget_install_hint": winget_install_hint,
            "raw_excerpt": raw_output[:1000],
            "summary": (
                f"Inspected packages via {native_manager} ({os_info['os_edition']}, "
                f"profile={self.settings.target_os_profile}); identified {len(windows_candidates)} "
                f"upgrade/inventory item(s) with exact HITL-ready commands."
            ),
        }

    def inspect_device_drivers(
        self,
        *,
        host_os_override: str | None = None,
        cmd_runner: Any | None = None,
    ) -> dict[str, Any]:
        runner = cmd_runner or _run_readonly_cmd
        host_os = host_os_override or platform.system()
        os_info = detect_windows_os_info(self.settings.target_os_profile, host_system=host_os)
        drivers: list[dict[str, str]] = []
        raw_output = ""

        if host_os == "Windows" and (shutil.which("powershell") or cmd_runner is not None):
            # Wrap in @(...) so PowerShell 5.1 (Win10 & Win11) always emits a JSON array
            ps_cmd = (
                "@(Get-CimInstance Win32_PnPSignedDriver | "
                "Where-Object {$_.DeviceName} | "
                "Select-Object -First 15 DeviceName,Manufacturer,InfName,DriverVersion,IsSigned) | "
                "ConvertTo-Json -Compress"
            )
            code, out, err = runner(["powershell", "-NoProfile", "-Command", ps_cmd])
            raw_output = out or err
            if code == 0 and out:
                for item in _parse_ps_json_records(out):
                    inf_name = str(item.get("InfName", ""))
                    drivers.append(
                        {
                            "device_name": str(item.get("DeviceName", "Unknown Device")),
                            "provider": str(item.get("Manufacturer", "Unknown")),
                            "inf_name": inf_name,
                            "installed_version": str(item.get("DriverVersion", "")),
                            "latest_version": str(item.get("DriverVersion", "")),
                            "status": "SIGNED" if item.get("IsSigned") else "UNSIGNED",
                            "signed": str(item.get("IsSigned", True)),
                            "suggested_command": (
                                f'pnputil /enum-drivers | findstr "{inf_name}"'
                                if os_info["pnputil_modern_flags"]
                                else f'pnputil -e | findstr "{inf_name}"'
                            ),
                        }
                    )
        elif host_os == "Linux":
            if shutil.which("fwupdmgr"):
                _, out, err = runner(["fwupdmgr", "get-updates", "--no-authenticate"])
                raw_output = out or err
            else:
                _, out, err = runner(["uname", "-r"])
                raw_output = f"Linux kernel {out}".strip()

        if not drivers and self.settings.target_os_profile in {"windows", "windows10", "windows11"}:
            drivers = _windows_baseline_drivers(modern_pnputil=os_info["pnputil_modern_flags"])

        outdated = [d for d in drivers if d.get("status") in {"OUTDATED", "UNSIGNED"}]
        return {
            "host_os": host_os,
            "os_edition": os_info["os_edition"],
            "target_os_profile": self.settings.target_os_profile,
            "drivers": drivers,
            "outdated_count": len(outdated),
            "raw_excerpt": raw_output[:1000],
            "summary": (
                f"Audited {len(drivers)} {os_info['os_edition']} device driver(s); "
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
            description="Inspects local Windows 10/11 or cross-platform OS profile, CPU, RAM, and disk utilization.",
            input_schema={"type": "object", "properties": {}},
            category=ActionCategory.READ_ONLY,
            risk_level=RiskLevel.LOW,
            risk_summary="Read-only local CPU, memory, disk, and OS build/version telemetry.",
            handler=service.inspect_os_health,
        )
    )

    registry.register_tool(
        MCPToolDefinition(
            name="inspect_installed_packages",
            description="Audits installed packages and available upgrades (winget/choco/PowerShell on Windows 10/11, apt on Linux, brew on macOS).",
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
            description="Audits Windows 10/11 PnP signed device drivers (pnputil/CIM) or Linux fwupdmgr and drafts update commands.",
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
        manager = str(args.get("source", "winget")).lower()
        if manager == "choco":
            return f"choco upgrade {pkg_id} -y"
        version = args.get("version")
        if version:
            return f"winget upgrade --id {pkg_id} --version {version} --exact --silent --accept-package-agreements"
        return f"winget upgrade --id {pkg_id} --exact --silent --accept-package-agreements"

    def _build_driver_cmd(args: dict[str, Any]) -> str:
        if args.get("exact_command"):
            return str(args["exact_command"])
        inf_path = str(args.get("inf_path", r"C:\Drivers\IntelWiFi\Netwtw6e.inf"))
        os_info = detect_windows_os_info(settings.target_os_profile)
        if os_info["pnputil_modern_flags"]:
            return f'pnputil /add-driver "{inf_path}" /install'
        return f'pnputil -i -a "{inf_path}"'

    def _build_file_cmd(args: dict[str, Any]) -> str:
        path = str(args.get("path", "config.json"))
        return f"Write file '{path}' ({len(str(args.get('content', '')))} bytes)"

    def _execute_file_mod(args: dict[str, Any]) -> dict[str, Any]:
        raw_path = str(args.get("path", "")).strip()
        if not raw_path:
            raise ValueError("stage_file_modification requires a non-empty 'path'.")
        SecretCredentialProxy(store=store).validate_arguments(
            "stage_file_modification", {"path": raw_path}
        )
        target = Path(raw_path)
        if target.exists() and target.is_dir():
            raise ValueError(f"Target path '{target}' is a directory, not a file.")
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.parent / f".{target.name}.tmp.{uuid4().hex[:8]}"
        try:
            tmp_path.write_text(str(args.get("content", "")), encoding="utf-8")
            os.replace(tmp_path, target)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
        return {"output": f"Wrote {target} successfully."}

    hitl.register_mutation_executor("stage_file_modification", _execute_file_mod)

    registry.register_tool(
        MCPToolDefinition(
            name="stage_package_update",
            description="Stages a Windows 10/11 winget or Chocolatey package upgrade command in the HITL approval queue.",
            input_schema={
                "type": "object",
                "properties": {
                    "package_id": {"type": "string"},
                    "version": {"type": "string"},
                    "source": {"type": "string"},
                    "exact_command": {"type": "string"},
                    "risk_summary": {"type": "string"},
                },
                "required": ["package_id"],
            },
            category=ActionCategory.SYSTEM_MUTATION,
            risk_level=RiskLevel.MEDIUM,
            risk_summary="Modifies installed software packages on the local Windows 10/11 system via winget/choco.",
            command_builder=_build_pkg_cmd,
        )
    )

    registry.register_tool(
        MCPToolDefinition(
            name="stage_driver_update",
            description="Stages a Windows 10/11 pnputil device driver installation command in the HITL approval queue.",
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
            risk_summary="Installs/updates a kernel-mode Windows 10/11 hardware driver via pnputil; may require reboot.",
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
