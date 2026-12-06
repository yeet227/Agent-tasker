"""Windows 10/11 OS detection, hardware tier profiler, and automated multi-size Ollama model manager."""

from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import psutil

from agent_tasker.config import Settings
from agent_tasker.database import SQLiteStateStore

_BUILD_RE = re.compile(r"(?:\d+\.\d+\.)?(\d{4,6})")
_ENV_LOCK = threading.Lock()

MODEL_CATALOG: list[dict[str, Any]] = [
    {
        "name": "qwen2.5:1.5b",
        "size_class": "small",
        "parameters": "1.5B",
        "size_gb": 1.0,
        "min_ram_gb": 4.0,
        "min_vram_gb": 0.0,
        "role": "fast_worker",
        "description": "Ultra-lightweight model for low-RAM laptops (4-8 GB) and instant worker subtasks.",
    },
    {
        "name": "llama3.2:1b",
        "size_class": "small",
        "parameters": "1B",
        "size_gb": 1.3,
        "min_ram_gb": 4.0,
        "min_vram_gb": 0.0,
        "role": "fast_worker",
        "description": "Compact Llama 3.2 1B for ultra-light CPU inference and low-latency routing.",
    },
    {
        "name": "qwen2.5:3b",
        "size_class": "small",
        "parameters": "3B",
        "size_gb": 1.9,
        "min_ram_gb": 6.0,
        "min_vram_gb": 0.0,
        "role": "fast_worker",
        "description": "Fast 3B assistant model balancing speed and structured JSON reliability on laptops.",
    },
    {
        "name": "llama3.2:3b",
        "size_class": "small",
        "parameters": "3B",
        "size_gb": 2.0,
        "min_ram_gb": 8.0,
        "min_vram_gb": 0.0,
        "role": "general_supervisor",
        "description": "Balanced 3B default for 8-16 GB laptops and fast secondary worker subtasks.",
    },
    {
        "name": "phi3:mini",
        "size_class": "small",
        "parameters": "3.8B",
        "size_gb": 2.2,
        "min_ram_gb": 8.0,
        "min_vram_gb": 0.0,
        "role": "coding_specialist",
        "description": "Microsoft Phi-3 Mini 3.8B tuned for concise reasoning on thin-and-light laptops.",
    },
    {
        "name": "qwen2.5:7b",
        "size_class": "medium",
        "parameters": "7B",
        "size_gb": 4.7,
        "min_ram_gb": 12.0,
        "min_vram_gb": 6.0,
        "role": "general_supervisor",
        "description": "Strong 7B general reasoning & structured JSON model for 6-8 GB VRAM or 16+ GB RAM.",
    },
    {
        "name": "llama3.1:8b",
        "size_class": "medium",
        "parameters": "8B",
        "size_gb": 4.9,
        "min_ram_gb": 16.0,
        "min_vram_gb": 8.0,
        "role": "general_supervisor",
        "description": "Standard 8B desktop workhorse for Supervisor planning and tool orchestration.",
    },
    {
        "name": "qwen2.5-coder:7b",
        "size_class": "medium",
        "parameters": "7B",
        "size_gb": 4.7,
        "min_ram_gb": 16.0,
        "min_vram_gb": 6.0,
        "role": "coding_specialist",
        "description": "Specialized 7B code, PowerShell, and diagnostics model for local desktop maintenance.",
    },
    {
        "name": "qwen2.5:14b",
        "size_class": "large",
        "parameters": "14B",
        "size_gb": 9.0,
        "min_ram_gb": 24.0,
        "min_vram_gb": 12.0,
        "role": "heavy_reasoning",
        "description": "High-accuracy 14B model for 12-16 GB VRAM GPUs or 32+ GB RAM workstations.",
    },
    {
        "name": "qwen2.5-coder:14b",
        "size_class": "large",
        "parameters": "14B",
        "size_gb": 9.0,
        "min_ram_gb": 24.0,
        "min_vram_gb": 12.0,
        "role": "coding_specialist",
        "description": "Workstation 14B code and multi-agent verification specialist.",
    },
    {
        "name": "qwen2.5:32b",
        "size_class": "xl",
        "parameters": "32B",
        "size_gb": 19.8,
        "min_ram_gb": 48.0,
        "min_vram_gb": 22.0,
        "role": "heavy_reasoning",
        "description": "Flagship 32B local reasoning model for 24+ GB VRAM GPUs (RTX 3090/4090/5090) or 64 GB RAM.",
    },
]

_MODEL_BY_NAME: dict[str, dict[str, Any]] = {m["name"]: m for m in MODEL_CATALOG}

HARDWARE_TIERS: dict[str, dict[str, Any]] = {
    "ultra_light": {
        "label": "Ultra-Light Laptop (< 8 GB RAM)",
        "models": ["qwen2.5:1.5b", "llama3.2:1b"],
        "primary_model": "qwen2.5:1.5b",
        "fast_model": "llama3.2:1b",
        "recommended_workers": 2,
    },
    "laptop": {
        "label": "Standard Laptop (8-16 GB RAM, CPU / iGPU)",
        "models": ["llama3.2:3b", "qwen2.5:1.5b", "phi3:mini"],
        "primary_model": "llama3.2:3b",
        "fast_model": "qwen2.5:1.5b",
        "recommended_workers": 3,
    },
    "desktop": {
        "label": "Performance Desktop (16-32 GB RAM / 8 GB VRAM)",
        "models": ["llama3.1:8b", "llama3.2:3b", "qwen2.5:7b"],
        "primary_model": "llama3.1:8b",
        "fast_model": "llama3.2:3b",
        "recommended_workers": 4,
    },
    "workstation": {
        "label": "Workstation (32+ GB RAM / 12-16 GB VRAM)",
        "models": ["qwen2.5:14b", "llama3.1:8b", "qwen2.5-coder:14b", "llama3.2:3b"],
        "primary_model": "qwen2.5:14b",
        "fast_model": "llama3.1:8b",
        "recommended_workers": 6,
    },
    "enthusiast": {
        "label": "Enthusiast GPU / Server (48+ GB RAM / 22+ GB VRAM)",
        "models": ["qwen2.5:32b", "qwen2.5:14b", "llama3.1:8b", "llama3.2:3b"],
        "primary_model": "qwen2.5:32b",
        "fast_model": "llama3.1:8b",
        "recommended_workers": 6,
    },
    "all_sizes": {
        "label": "Multi-Size Complete Pack (Small + Medium + Large/XL)",
        "models": ["llama3.2:3b", "qwen2.5:1.5b", "llama3.1:8b", "qwen2.5:14b", "qwen2.5:32b"],
        "primary_model": "qwen2.5:14b",
        "fast_model": "llama3.2:3b",
        "recommended_workers": 4,
    },
}


def _parse_windows_build(version_str: str | None) -> int | None:
    if not version_str:
        return None
    parts = [p for p in version_str.strip().split(".") if p.isdigit()]
    if len(parts) >= 3:
        return int(parts[2])
    match = _BUILD_RE.search(version_str)
    if match:
        return int(match.group(1))
    return None


def detect_windows_os_info(
    target_os_profile: str = "windows",
    *,
    host_system: str | None = None,
    host_version: str | None = None,
    host_release: str | None = None,
    winget_path: str | None = None,
    choco_path: str | None = None,
) -> dict[str, Any]:
    """
    Detect Windows 10 vs Windows 11 accurately using build numbers (>= 22000 => Windows 11)
    and inspect available Windows package managers (winget, choco, powershell fallback).
    """
    sys_name = host_system or platform.system()
    ver_str = host_version if host_version is not None else platform.version()
    rel_str = host_release if host_release is not None else platform.release()
    arch = platform.machine() or "AMD64"

    winget_avail = (winget_path if winget_path is not None else shutil.which("winget")) is not None
    choco_avail = (choco_path if choco_path is not None else shutil.which("choco")) is not None
    build_num = _parse_windows_build(ver_str) if sys_name == "Windows" else None

    if target_os_profile == "windows10":
        return {
            "host_os": sys_name,
            "os_family": "windows",
            "os_edition": "Windows 10",
            "os_build": build_num or 19045,
            "display_os": f"Windows 10 ({arch})",
            "is_windows10": True,
            "is_windows11": False,
            "winget_available": winget_avail,
            "choco_available": choco_avail,
            "pnputil_modern_flags": (build_num or 19045) >= 14393,
            "recommended_package_manager": (
                "winget" if winget_avail else ("choco" if choco_avail else "winget")
            ),
        }

    if target_os_profile == "windows11":
        return {
            "host_os": sys_name,
            "os_family": "windows",
            "os_edition": "Windows 11",
            "os_build": build_num or 22631,
            "display_os": f"Windows 11 ({arch})",
            "is_windows10": False,
            "is_windows11": True,
            "winget_available": winget_avail,
            "choco_available": choco_avail,
            "pnputil_modern_flags": True,
            "recommended_package_manager": "winget" if winget_avail else ("choco" if choco_avail else "winget"),
        }

    if sys_name == "Windows":
        is_win11 = (build_num is not None and build_num >= 22000) or rel_str.strip() == "11"
        edition = "Windows 11" if is_win11 else "Windows 10"
        pkg_mgr = "winget" if winget_avail else ("choco" if choco_avail else "powershell")
        return {
            "host_os": "Windows",
            "os_family": "windows",
            "os_edition": edition,
            "os_build": build_num,
            "display_os": f"{edition} (Build {build_num or rel_str}, {arch})",
            "is_windows10": not is_win11,
            "is_windows11": is_win11,
            "winget_available": winget_avail,
            "choco_available": choco_avail,
            "pnputil_modern_flags": True if build_num is None else build_num >= 14393,
            "recommended_package_manager": pkg_mgr,
        }

    if target_os_profile == "windows":
        return {
            "host_os": sys_name,
            "os_family": "windows",
            "os_edition": "Windows 10 / 11 Compatible",
            "os_build": None,
            "display_os": f"Windows 10 / 11 Profile ({sys_name} Host)",
            "is_windows10": True,
            "is_windows11": True,
            "winget_available": winget_avail,
            "choco_available": choco_avail,
            "pnputil_modern_flags": True,
            "recommended_package_manager": "winget",
        }

    # target_os_profile == "auto" on Linux/macOS
    pkg_mgr = "brew" if sys_name == "Darwin" else "apt"
    return {
        "host_os": sys_name,
        "os_family": sys_name.lower(),
        "os_edition": f"{sys_name} {rel_str}",
        "os_build": None,
        "display_os": f"{sys_name} {rel_str} ({arch})",
        "is_windows10": False,
        "is_windows11": False,
        "winget_available": False,
        "choco_available": False,
        "pnputil_modern_flags": False,
        "recommended_package_manager": pkg_mgr,
    }


def update_env_file(env_path: Path | str, updates: dict[str, str]) -> Path:
    """Thread-safe, BOM-safe atomic update/append of key=value entries in .env."""
    path = Path(env_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cleaned_updates = {
        str(k).strip(): str(v).replace("\r", "").replace("\n", "")
        for k, v in updates.items()
        if str(k).strip()
    }

    with _ENV_LOCK:
        if not path.exists():
            example = path.parent / ".env.example"
            if example.exists():
                initial = example.read_text(encoding="utf-8-sig")
            else:
                initial = ""
        else:
            initial = path.read_text(encoding="utf-8-sig")

        lines = initial.splitlines()
        remaining = dict(cleaned_updates)
        new_lines: list[str] = []

        for line in lines:
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in line:
                key = line.split("=", 1)[0].strip()
                if key in remaining:
                    new_lines.append(f"{key}={remaining.pop(key)}")
                    continue
            new_lines.append(line)

        for key, val in remaining.items():
            new_lines.append(f"{key}={val}")

        payload = "\n".join(new_lines) + "\n"
        tmp_path = path.with_name(f".{path.name}.tmp.{uuid4().hex[:8]}")
        try:
            tmp_path.write_text(payload, encoding="utf-8")
            os.replace(tmp_path, path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise
    return path


def _default_gpu_and_vram() -> tuple[str, float]:
    """Detect primary/highest-VRAM GPU name and total VRAM in GB on Windows 10/11 or Linux."""
    if shutil.which("nvidia-smi"):
        try:
            proc = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=name,memory.total",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                best_name = ""
                best_vram = 0.0
                for raw_line in proc.stdout.strip().splitlines():
                    if "," not in raw_line:
                        continue
                    name_s, total_mb_s = [p.strip() for p in raw_line.split(",")[:2]]
                    vram_gb = round(float(total_mb_s) / 1024.0, 2)
                    if vram_gb >= best_vram:
                        best_vram = vram_gb
                        best_name = name_s
                if best_name:
                    return best_name, best_vram
        except Exception:
            pass

    if platform.system() == "Windows" and shutil.which("powershell"):
        # Query 64-bit HardwareInformation.qwMemorySize registry (handles QWORD and REG_BINARY byte arrays)
        ps_script = (
            "$maxVram = 0; $gpuName = 'Integrated / Unknown GPU'; "
            "$reg = Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Class\\{4d36e968-e325-11ce-bfc1-08002be10318}\\0*' -ErrorAction SilentlyContinue; "
            "foreach ($r in $reg) { "
            "  try { "
            "    $bytes = 0; "
            "    $qw = $r.'HardwareInformation.qwMemorySize'; "
            "    $dw = $r.'HardwareInformation.MemorySize'; "
            "    if ($null -ne $qw) { "
            "      if ($qw -is [byte[]]) { "
            "        if ($qw.Length -ge 8) { $bytes = [double][System.BitConverter]::ToUInt64($qw, 0) } "
            "        elseif ($qw.Length -ge 4) { $bytes = [double][System.BitConverter]::ToUInt32($qw, 0) } "
            "      } else { $bytes = [double]$qw } "
            "    } elseif ($null -ne $dw) { "
            "      if ($dw -is [byte[]]) { "
            "        if ($dw.Length -ge 8) { $bytes = [double][System.BitConverter]::ToUInt64($dw, 0) } "
            "        elseif ($dw.Length -ge 4) { $bytes = [double][System.BitConverter]::ToUInt32($dw, 0) } "
            "      } else { $bytes = [double]$dw } "
            "    } "
            "    if ($bytes -gt $maxVram) { $maxVram = $bytes; if ($r.DriverDesc) { $gpuName = $r.DriverDesc } } "
            "  } catch {} "
            "}; "
            "if ($maxVram -eq 0) { "
            "  $vc = Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue | Sort-Object AdapterRAM -Descending | Select-Object -First 1; "
            "  if ($vc) { $gpuName = $vc.Name; if ($vc.AdapterRAM) { $maxVram = [double]$vc.AdapterRAM } } "
            "}; "
            "Write-Output ($gpuName + '|' + [math]::Round($maxVram / 1GB, 2))"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if proc.returncode == 0 and "|" in proc.stdout:
                name_s, vram_s = proc.stdout.strip().splitlines()[-1].split("|", 1)
                return name_s.strip() or "Windows GPU", float(vram_s.strip() or 0.0)
        except Exception:
            pass

    return "CPU / Integrated Graphics", 0.0


def _default_is_laptop() -> bool:
    try:
        bat = psutil.sensors_battery()
        if bat is not None:
            return True
    except Exception:
        pass
    if platform.system() == "Windows" and shutil.which("powershell"):
        try:
            proc = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "(Get-CimInstance Win32_SystemEnclosure).ChassisTypes -join ','",
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                laptop_chassis = {"8", "9", "10", "11", "12", "14", "18", "21", "30", "31", "32"}
                found = {c.strip() for c in proc.stdout.split(",") if c.strip()}
                if found & laptop_chassis:
                    return True
        except Exception:
            pass
    return False


class LocalModelManager:
    """Detects hardware + Windows 10/11 profile and installs tailored multi-size Ollama models."""

    def __init__(
        self,
        *,
        settings: Settings,
        store: SQLiteStateStore | None = None,
        ram_gb_probe: Callable[[], float] | None = None,
        vram_gb_probe: Callable[[], float] | None = None,
        gpu_name_probe: Callable[[], str] | None = None,
        disk_free_gb_probe: Callable[[], float] | None = None,
        cpu_cores_probe: Callable[[], int] | None = None,
        is_laptop_probe: Callable[[], bool] | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self._ram_gb_probe = ram_gb_probe
        self._vram_gb_probe = vram_gb_probe
        self._gpu_name_probe = gpu_name_probe
        self._disk_free_gb_probe = disk_free_gb_probe
        self._cpu_cores_probe = cpu_cores_probe
        self._is_laptop_probe = is_laptop_probe
        self._http_client = http_client
        self._hw_lock = threading.Lock()
        self._hw_cache: dict[str, Any] | None = None
        self._hw_cache_ts: float = 0.0

    def _has_custom_probes(self) -> bool:
        return any(
            probe is not None
            for probe in (
                self._ram_gb_probe,
                self._vram_gb_probe,
                self._gpu_name_probe,
                self._disk_free_gb_probe,
                self._cpu_cores_probe,
                self._is_laptop_probe,
            )
        )

    def detect_hardware_profile(self, *, force_refresh: bool = False) -> dict[str, Any]:
        use_cache = not self._has_custom_probes() and not force_refresh
        if use_cache:
            with self._hw_lock:
                if self._hw_cache is not None and (time.monotonic() - self._hw_cache_ts) < 60.0:
                    return dict(self._hw_cache)

        ram_gb = (
            round(self._ram_gb_probe(), 2)
            if self._ram_gb_probe
            else round(psutil.virtual_memory().total / (1024**3), 2)
        )
        if self._vram_gb_probe is not None or self._gpu_name_probe is not None:
            gpu_name = self._gpu_name_probe() if self._gpu_name_probe else "Simulated GPU"
            vram_gb = round(self._vram_gb_probe(), 2) if self._vram_gb_probe else 0.0
        else:
            gpu_name, vram_gb = _default_gpu_and_vram()

        disk_free_gb = (
            round(self._disk_free_gb_probe(), 2)
            if self._disk_free_gb_probe
            else round(psutil.disk_usage(str(Path.home())).free / (1024**3), 2)
        )
        cpu_cores = (
            int(self._cpu_cores_probe())
            if self._cpu_cores_probe
            else int(psutil.cpu_count(logical=True) or 2)
        )
        is_laptop = bool(self._is_laptop_probe()) if self._is_laptop_probe else _default_is_laptop()
        os_info = detect_windows_os_info(self.settings.target_os_profile)

        hw = {
            "cpu_cores_logical": cpu_cores,
            "ram_total_gb": ram_gb,
            "vram_total_gb": vram_gb,
            "gpu_name": gpu_name,
            "disk_free_gb": disk_free_gb,
            "form_factor": "laptop" if is_laptop else "desktop",
            "is_laptop": is_laptop,
            "os_info": os_info,
        }
        hw["recommended_tier"] = self.recommend_tier(hw)
        if not self._has_custom_probes():
            with self._hw_lock:
                self._hw_cache = dict(hw)
                self._hw_cache_ts = time.monotonic()
        return hw

    @staticmethod
    def recommend_tier(hw: dict[str, Any]) -> str:
        ram = float(hw.get("ram_total_gb", 8.0))
        vram = float(hw.get("vram_total_gb", 0.0))
        is_laptop = bool(hw.get("is_laptop", False))

        if vram >= 22.0 or (ram >= 60.0 and vram >= 16.0):
            return "enthusiast"
        if vram >= 14.0 or (ram >= 32.0 and vram >= 10.0) or ram >= 48.0:
            return "workstation"
        if vram >= 7.0 or (ram >= 24.0 and not is_laptop) or ram >= 32.0:
            return "desktop"
        if ram >= 7.5:
            return "laptop"
        return "ultra_light"

    def _model_fits_hardware(self, entry: dict[str, Any], hw: dict[str, Any]) -> bool:
        # Real 8/16/32 GB Windows 10/11 PCs often report 7.7/15.6/31.6 GB after firmware reserve
        ram = float(hw.get("ram_total_gb", 8.0)) + 0.5
        vram = float(hw.get("vram_total_gb", 0.0))
        if vram >= float(entry["min_vram_gb"]) and float(entry["min_vram_gb"]) > 0:
            return ram >= max(8.0, float(entry["min_ram_gb"]) * 0.75)
        return ram >= float(entry["min_ram_gb"])

    def build_install_plan(
        self,
        *,
        tier: str = "auto",
        mode: str = "pack",
        hardware: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        hw = hardware or self.detect_hardware_profile()
        resolved_tier = hw["recommended_tier"] if tier == "auto" else tier
        if resolved_tier not in HARDWARE_TIERS:
            resolved_tier = hw["recommended_tier"]

        spec = HARDWARE_TIERS[resolved_tier]
        candidate_models = (
            [spec["primary_model"]] if mode == "primary_only" else list(spec["models"])
        )

        notes: list[str] = []
        if resolved_tier == "all_sizes":
            # Only include XL 32B in all_sizes if hardware actually fits it
            xl_entry = _MODEL_BY_NAME.get("qwen2.5:32b")
            if xl_entry and not self._model_fits_hardware(xl_entry, hw):
                candidate_models = [m for m in candidate_models if m != "qwen2.5:32b"]
                notes.append(
                    "Skipped 32B XL model in all_sizes pack because hardware RAM/VRAM is below XL threshold."
                )

        usable_disk_gb = max(0.0, float(hw.get("disk_free_gb", 50.0)) - 2.5)
        selected: list[str] = []
        skipped: list[dict[str, str]] = []
        running_gb = 0.0

        for name in candidate_models:
            entry = _MODEL_BY_NAME.get(name)
            size_gb = float(entry["size_gb"]) if entry else 4.0
            if running_gb + size_gb <= usable_disk_gb:
                selected.append(name)
                running_gb += size_gb
            else:
                skipped.append({"model": name, "reason": f"Insufficient disk ({usable_disk_gb:.1f} GB usable)"})

        # Fallback if even the first/primary model couldn't fit on tight SSDs
        if not selected:
            for fallback_name in ("llama3.2:3b", "qwen2.5:1.5b", "llama3.2:1b"):
                fb_entry = _MODEL_BY_NAME[fallback_name]
                if fb_entry["size_gb"] <= usable_disk_gb or fallback_name == "llama3.2:1b":
                    selected.append(fallback_name)
                    running_gb = fb_entry["size_gb"]
                    notes.append(
                        f"Disk-space guard downgraded primary model to '{fallback_name}' ({fb_entry['size_gb']} GB)."
                    )
                    break

        if resolved_tier == "all_sizes" and selected:
            fitting_selected = [
                m
                for m in selected
                if m in _MODEL_BY_NAME and self._model_fits_hardware(_MODEL_BY_NAME[m], hw)
            ]
            if fitting_selected:
                primary_model = max(
                    fitting_selected,
                    key=lambda m: float(_MODEL_BY_NAME.get(m, {}).get("size_gb", 0.0)),
                )
            else:
                primary_model = selected[0]
        else:
            primary_model = selected[0] if selected else spec["primary_model"]

        if spec["fast_model"] in selected and spec["fast_model"] != primary_model:
            fast_model = spec["fast_model"]
        else:
            distinct = [m for m in selected if m != primary_model]
            if distinct:
                fast_model = min(
                    distinct, key=lambda m: float(_MODEL_BY_NAME.get(m, {}).get("size_gb", 99.0))
                )
            else:
                fast_model = primary_model

        return {
            "requested_tier": tier,
            "resolved_tier": resolved_tier,
            "tier_label": spec["label"],
            "mode": mode,
            "primary_model": primary_model,
            "fast_model": fast_model,
            "recommended_workers": min(int(spec["recommended_workers"]), max(1, int(hw["cpu_cores_logical"]))),
            "models_to_install": selected,
            "skipped_models": skipped,
            "total_download_gb": round(running_gb, 2),
            "disk_constrained": len(skipped) > 0,
            "notes": notes,
        }

    @staticmethod
    def find_ollama_binary() -> str | None:
        found = shutil.which("ollama")
        if found:
            return found
        if platform.system() == "Windows":
            local_app = os.environ.get("LOCALAPPDATA", "")
            candidates = [
                Path(local_app) / "Programs" / "Ollama" / "ollama.exe" if local_app else None,
                Path(r"C:\Program Files\Ollama\ollama.exe"),
            ]
            for c in candidates:
                if c and c.exists():
                    return str(c)
        return None

    async def get_ollama_status(self) -> dict[str, Any]:
        binary_path = self.find_ollama_binary()
        base_url = self.settings.ollama_base_url.rstrip("/")
        running = False
        installed: list[str] = []

        close_client = False
        client = self._http_client
        if client is None:
            client = httpx.AsyncClient(timeout=4.0)
            close_client = True

        try:
            resp = await client.get(f"{base_url}/api/tags")
            if resp.status_code == 200:
                running = True
                data = resp.json()
                installed = [str(m.get("name", "")) for m in data.get("models", []) if m.get("name")]
        except Exception:
            running = False
        finally:
            if close_client:
                await client.aclose()

        return {
            "binary_found": binary_path is not None,
            "binary_path": binary_path,
            "base_url": base_url,
            "running": running,
            "installed_models": installed,
        }

    async def get_catalog_with_status(self) -> dict[str, Any]:
        hw = self.detect_hardware_profile()
        ollama = await self.get_ollama_status()
        installed_set = set(ollama["installed_models"])
        # Handle tag normalization (e.g. "llama3.2:3b" matches "llama3.2:3b")
        catalog_items = []
        for entry in MODEL_CATALOG:
            item = dict(entry)
            item["installed"] = entry["name"] in installed_set or f"{entry['name']}:latest" in installed_set
            item["fits_hardware"] = self._model_fits_hardware(entry, hw)
            catalog_items.append(item)

        return {
            "hardware": hw,
            "ollama": ollama,
            "tiers": HARDWARE_TIERS,
            "catalog": catalog_items,
            "active_primary_model": self.settings.ollama_model,
            "active_fast_model": self.settings.ollama_fast_model,
            "active_tier": self.settings.model_tier,
            "recommended_plan": self.build_install_plan(
                tier=self.settings.model_tier, mode="pack", hardware=hw
            ),
        }

    async def pull_model(self, model_name: str, *, dry_run: bool = False) -> dict[str, Any]:
        if dry_run:
            return {
                "model": model_name,
                "status": "DRY_RUN_PLANNED",
                "command": f"ollama pull {model_name}",
                "message": f"Planned pull for '{model_name}' via Ollama.",
            }

        if self.store is not None:
            self.store.add_log(
                level="INFO",
                event_type="MODEL_PULL_STARTED",
                message=f"Pulling local AI model '{model_name}' via Ollama",
                worker_id="model-manager",
                metadata={"model": model_name},
            )

        base_url = self.settings.ollama_base_url.rstrip("/")
        close_client = False
        client = self._http_client
        if client is None:
            client = httpx.AsyncClient(timeout=600.0)
            close_client = True

        http_err = ""
        try:
            resp = await client.post(
                f"{base_url}/api/pull",
                json={"name": model_name, "stream": False},
            )
            if resp.status_code == 200:
                stream_error: str | None = None
                body_text = (resp.text or "").strip()
                if body_text:
                    for raw_line in body_text.splitlines():
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            parsed = json.loads(line)
                            if isinstance(parsed, dict) and parsed.get("error"):
                                stream_error = str(parsed["error"])
                                break
                        except ValueError:
                            continue
                if stream_error:
                    http_err = stream_error
                else:
                    if self.store is not None:
                        self.store.add_log(
                            level="INFO",
                            event_type="MODEL_PULL_COMPLETED",
                            message=f"Successfully installed local AI model '{model_name}'",
                            worker_id="model-manager",
                            metadata={"model": model_name},
                        )
                    return {
                        "model": model_name,
                        "status": "INSTALLED",
                        "method": "ollama_http_api",
                        "message": f"Model '{model_name}' installed cleanly.",
                    }
            else:
                http_err = f"HTTP {resp.status_code}"
        except Exception as exc:
            http_err = str(exc)
        finally:
            if close_client:
                await client.aclose()

        # Fallback to ollama CLI if HTTP endpoint failed/errored while binary exists
        binary = self.find_ollama_binary()
        if binary:
            proc = await asyncio.to_thread(
                subprocess.run,
                [binary, "pull", model_name],
                capture_output=True,
                text=True,
                timeout=900,
                check=False,
            )
            if proc.returncode == 0:
                if self.store is not None:
                    self.store.add_log(
                        level="INFO",
                        event_type="MODEL_PULL_COMPLETED",
                        message=f"Successfully installed '{model_name}' via Ollama CLI",
                        worker_id="model-manager",
                        metadata={"model": model_name},
                    )
                return {
                    "model": model_name,
                    "status": "INSTALLED",
                    "method": "ollama_cli",
                    "message": f"Model '{model_name}' installed via Ollama CLI.",
                }
            http_err = (proc.stderr or proc.stdout or http_err).strip()

        if self.store is not None:
            self.store.add_log(
                level="WARNING",
                event_type="MODEL_PULL_FAILED",
                message=f"Could not pull '{model_name}': {http_err}",
                worker_id="model-manager",
                metadata={"model": model_name, "error": http_err},
            )
        return {
            "model": model_name,
            "status": "FAILED",
            "message": f"Ollama unavailable or pull failed for '{model_name}': {http_err}",
        }

    def set_active_models(
        self,
        *,
        primary_model: str,
        fast_model: str | None = None,
        model_tier: str | None = None,
        recommended_workers: int | None = None,
        update_env: bool = True,
        env_path: Path | str = ".env",
    ) -> dict[str, Any]:
        clean_primary = (primary_model or "").strip()
        if not clean_primary:
            raise ValueError("primary_model cannot be empty")
        self.settings.ollama_model = clean_primary
        if fast_model is not None and fast_model.strip():
            self.settings.ollama_fast_model = fast_model.strip()
        if model_tier and (model_tier in HARDWARE_TIERS or model_tier == "auto"):
            self.settings.model_tier = model_tier  # type: ignore[assignment]
        if recommended_workers is not None:
            self.settings.max_concurrent_workers = max(1, min(32, int(recommended_workers)))

        env_written = False
        if update_env:
            updates = {
                "OLLAMA_MODEL": self.settings.ollama_model,
                "OLLAMA_FAST_MODEL": self.settings.ollama_fast_model,
                "MODEL_TIER": self.settings.model_tier,
                "MAX_CONCURRENT_WORKERS": str(self.settings.max_concurrent_workers),
            }
            update_env_file(env_path, updates)
            env_written = True

        return {
            "active_primary_model": self.settings.ollama_model,
            "active_fast_model": self.settings.ollama_fast_model,
            "model_tier": self.settings.model_tier,
            "max_concurrent_workers": self.settings.max_concurrent_workers,
            "env_updated": env_written,
        }

    async def install_tier_pack(
        self,
        *,
        tier: str = "auto",
        mode: str = "pack",
        update_env: bool = True,
        env_path: Path | str = ".env",
        dry_run: bool = False,
    ) -> dict[str, Any]:
        hw = self.detect_hardware_profile()
        plan = self.build_install_plan(tier=tier, mode=mode, hardware=hw)
        ollama = await self.get_ollama_status()
        installed_set = set(ollama["installed_models"])

        results: list[dict[str, Any]] = []
        for model_name in plan["models_to_install"]:
            if not dry_run and model_name in installed_set:
                results.append(
                    {
                        "model": model_name,
                        "status": "ALREADY_INSTALLED",
                        "message": f"'{model_name}' already present in local Ollama store.",
                    }
                )
            else:
                res = await self.pull_model(model_name, dry_run=dry_run)
                results.append(res)

        if dry_run:
            return {
                "hardware": hw,
                "plan": plan,
                "ollama_running": ollama["running"],
                "results": results,
                "active_primary_model": plan["primary_model"],
                "active_fast_model": plan["fast_model"],
                "env_updated": False,
            }

        ready_models = [
            r["model"] for r in results if r.get("status") in {"INSTALLED", "ALREADY_INSTALLED"}
        ]
        if ready_models:
            chosen_primary = (
                plan["primary_model"]
                if plan["primary_model"] in ready_models
                else ready_models[0]
            )
            chosen_fast = (
                plan["fast_model"]
                if plan["fast_model"] in ready_models
                else next((m for m in ready_models if m != chosen_primary), chosen_primary)
            )
            env_state = self.set_active_models(
                primary_model=chosen_primary,
                fast_model=chosen_fast,
                model_tier=plan["resolved_tier"],
                recommended_workers=plan["recommended_workers"],
                update_env=update_env,
                env_path=env_path,
            )
            active_primary = env_state["active_primary_model"]
            active_fast = env_state["active_fast_model"]
            env_updated = env_state["env_updated"]
        else:
            active_primary = self.settings.ollama_model
            active_fast = self.settings.ollama_fast_model
            env_updated = False

        return {
            "hardware": hw,
            "plan": plan,
            "ollama_running": ollama["running"],
            "results": results,
            "active_primary_model": active_primary,
            "active_fast_model": active_fast,
            "env_updated": env_updated,
        }
