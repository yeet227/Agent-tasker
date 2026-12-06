"""Swarm Resource & Secret Governor protecting RAM, VRAM, token budgets, .env secrets, and browser cookies."""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Callable
from typing import Any

import psutil

from agent_tasker.config import Settings
from agent_tasker.database import SQLiteStateStore


class ResourceLimitExceededError(Exception):
    """Raised when RAM, VRAM, or per-task token budget exceeds governor limits."""

    def __init__(self, limit_type: str, current_value: float, max_value: float) -> None:
        self.limit_type = limit_type
        self.current_value = current_value
        self.max_value = max_value
        super().__init__(
            f"SwarmResourceGovernor blocked execution: {limit_type} ({current_value}) > cap ({max_value})"
        )


class CredentialAccessViolation(Exception):
    """Raised when a worker attempts to access .env secrets, SSH keys, or browser cookie stores."""

    def __init__(self, target: str, reason: str) -> None:
        self.target = target
        self.reason = reason
        super().__init__(f"SecretCredentialProxy blocked '{target}': {reason}")


_PROTECTED_PATH_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(^|[\\/])\.env(\.local|\.prod|\.dev)?$", re.IGNORECASE),
        "Direct worker access to .env secret configuration is prohibited.",
    ),
    (
        re.compile(
            r"(cookies(-journal)?|login\s*data|local\s*state|web\s*data|appdata[\\/]local[\\/](google[\\/]chrome|microsoft[\\/]edge)|\.mozilla[\\/]firefox)",
            re.IGNORECASE,
        ),
        "Direct worker access to host browser cookies or credential profiles is prohibited.",
    ),
    (
        re.compile(
            r"(\.ssh[\\/](id_rsa|id_ed25519|authorized_keys)|/etc/shadow|\\sam$|ntds\.dit|api[_-]?key)",
            re.IGNORECASE,
        ),
        "Direct worker access to private keys, SAM/shadow hives, or raw API credentials is prohibited.",
    ),
)

_SECRET_SCRUB_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bAIza[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"(?i)(OPENAI_API_KEY|ANTHROPIC_API_KEY|GEMINI_API_KEY|GH_TOKEN)\s*=\s*\S+"),
)


class SecretCredentialProxy:
    """Isolates worker agents from .env secrets, browser cookie stores, and raw credentials."""

    def __init__(self, store: SQLiteStateStore | None = None) -> None:
        self.store = store
        self.blocked_count = 0

    def validate_arguments(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        task_id: str | None = None,
        worker_id: str | None = None,
    ) -> None:
        # Allow legitimate write via explicitly HITL-gated stage_file_modification only if not touching .env/cookies
        for key, value in arguments.items():
            text = str(value)
            for pattern, reason in _PROTECTED_PATH_PATTERNS:
                if pattern.search(text):
                    self.blocked_count += 1
                    if self.store is not None:
                        self.store.add_log(
                            level="ERROR",
                            event_type="CREDENTIAL_PROXY_BLOCK",
                            message=f"SecretCredentialProxy blocked '{tool_name}' ({key}): {reason}",
                            task_id=task_id,
                            worker_id=worker_id,
                            metadata={"tool_name": tool_name, "argument": key, "excerpt": text[:120]},
                        )
                    raise CredentialAccessViolation(text[:120], reason)

    @staticmethod
    def redact_secrets(text: str) -> str:
        redacted = text
        for pattern in _SECRET_SCRUB_PATTERNS:
            redacted = pattern.sub("[REDACTED_SECRET]", redacted)
        return redacted

    def sanitize_payload(self, payload: Any) -> Any:
        if isinstance(payload, str):
            return self.redact_secrets(payload)
        if isinstance(payload, list):
            return [self.sanitize_payload(item) for item in payload]
        if isinstance(payload, dict):
            return {k: self.sanitize_payload(v) for k, v in payload.items()}
        return payload


def _default_vram_probe() -> float:
    """Return GPU VRAM utilization % via nvidia-smi if available, otherwise 0.0%."""
    if shutil.which("nvidia-smi"):
        try:
            proc = subprocess.run(
                [
                    "nvidia-smi",
                    "--query-gpu=memory.used,memory.total",
                    "--format=csv,noheader,nounits",
                ],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                line = proc.stdout.strip().splitlines()[0]
                used_s, total_s = [p.strip() for p in line.split(",")[:2]]
                used, total = float(used_s), float(total_s)
                if total > 0:
                    return round((used / total) * 100.0, 1)
        except Exception:
            pass
    return 0.0


class SwarmResourceGovernor:
    """Enforces max concurrency, RAM/VRAM thresholds, and per-task token budgets."""

    def __init__(
        self,
        *,
        settings: Settings,
        store: SQLiteStateStore,
        ram_probe: Callable[[], float] | None = None,
        vram_probe: Callable[[], float] | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self._ram_probe = ram_probe or (lambda: float(psutil.virtual_memory().percent))
        self._vram_probe = vram_probe or _default_vram_probe
        self._task_tokens: dict[str, int] = {}

    def get_task_tokens(self, task_id: str) -> int:
        return self._task_tokens.get(task_id, 0)

    def record_tokens(self, task_id: str, tokens: int) -> int:
        total = self._task_tokens.get(task_id, 0) + max(0, int(tokens))
        self._task_tokens[task_id] = total
        return total

    def check_resources(
        self,
        *,
        task_id: str,
        requested_tokens: int = 0,
        worker_id: str = "governor",
    ) -> dict[str, Any]:
        ram_pct = round(self._ram_probe(), 1)
        vram_pct = round(self._vram_probe(), 1)
        projected_tokens = self.get_task_tokens(task_id) + max(0, requested_tokens)

        if ram_pct > self.settings.max_ram_usage_percent:
            self.store.add_log(
                level="WARNING",
                event_type="RESOURCE_GOVERNOR_THROTTLE",
                message=f"RAM {ram_pct}% exceeds cap {self.settings.max_ram_usage_percent}%",
                task_id=task_id,
                worker_id=worker_id,
                metadata={"ram_percent": ram_pct, "cap": self.settings.max_ram_usage_percent},
            )
            raise ResourceLimitExceededError(
                "RAM_PERCENT", ram_pct, self.settings.max_ram_usage_percent
            )

        if vram_pct > self.settings.max_vram_usage_percent:
            self.store.add_log(
                level="WARNING",
                event_type="RESOURCE_GOVERNOR_THROTTLE",
                message=f"VRAM {vram_pct}% exceeds cap {self.settings.max_vram_usage_percent}%",
                task_id=task_id,
                worker_id=worker_id,
                metadata={"vram_percent": vram_pct, "cap": self.settings.max_vram_usage_percent},
            )
            raise ResourceLimitExceededError(
                "VRAM_PERCENT", vram_pct, self.settings.max_vram_usage_percent
            )

        if projected_tokens > self.settings.per_task_token_budget:
            self.store.add_log(
                level="WARNING",
                event_type="RESOURCE_GOVERNOR_THROTTLE",
                message=(
                    f"Task token budget exceeded ({projected_tokens} > "
                    f"{self.settings.per_task_token_budget})"
                ),
                task_id=task_id,
                worker_id=worker_id,
                metadata={
                    "tokens": projected_tokens,
                    "budget": self.settings.per_task_token_budget,
                },
            )
            raise ResourceLimitExceededError(
                "TOKEN_BUDGET",
                float(projected_tokens),
                float(self.settings.per_task_token_budget),
            )

        return {
            "ram_percent": ram_pct,
            "vram_percent": vram_pct,
            "task_tokens": projected_tokens,
        }

    def snapshot(self, credential_proxy: SecretCredentialProxy | None = None) -> dict[str, Any]:
        return {
            "max_concurrent_workers": self.settings.max_concurrent_workers,
            "max_ram_usage_percent": self.settings.max_ram_usage_percent,
            "current_ram_percent": round(self._ram_probe(), 1),
            "max_vram_usage_percent": self.settings.max_vram_usage_percent,
            "current_vram_percent": round(self._vram_probe(), 1),
            "per_task_token_budget": self.settings.per_task_token_budget,
            "credential_proxy_blocks": credential_proxy.blocked_count if credential_proxy else 0,
        }
