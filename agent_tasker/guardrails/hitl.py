"""Human-in-the-Loop (HITL) execution gatekeeper blocking all SYSTEM_MUTATION actions."""

from __future__ import annotations

import platform
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from agent_tasker.database import SQLiteStateStore
from agent_tasker.schemas import ActionCategory, RiskLevel


class HITLBlockedError(Exception):
    """Raised when an autonomous path attempts to bypass HITL for a SYSTEM_MUTATION action."""

    def __init__(self, approval_id: str, exact_command: str, risk_summary: str) -> None:
        self.approval_id = approval_id
        self.exact_command = exact_command
        self.risk_summary = risk_summary
        super().__init__(
            f"SYSTEM_MUTATION blocked pending HITL approval [{approval_id}]: {exact_command}"
        )


@dataclass
class HITLPendingResult:
    approval_id: str
    status: str
    tool_name: str
    action_category: ActionCategory
    exact_command: str
    risk_level: str
    risk_summary: str
    message: str


MutationExecutor = Callable[[dict[str, Any]], dict[str, Any]]


class HITLGatekeeper:
    """
    Classifies tool execution into READ_ONLY (autonomous) vs SYSTEM_MUTATION (paused).
    Any SYSTEM_MUTATION tool call creates a PENDING_APPROVAL record in SQLite and blocks
    actual OS/file modification until explicitly approved via UI or CLI.
    """

    def __init__(
        self,
        store: SQLiteStateStore,
        *,
        execution_mode: str = "dry_run",
    ) -> None:
        self.store = store
        self.execution_mode = execution_mode
        self._executors: dict[str, MutationExecutor] = {}

    def register_mutation_executor(self, tool_name: str, executor: MutationExecutor) -> None:
        self._executors[tool_name] = executor

    def stage_mutation(
        self,
        *,
        task_id: str,
        subtask_id: str | None,
        worker_id: str,
        tool_name: str,
        exact_command: str,
        risk_summary: str,
        risk_level: RiskLevel = RiskLevel.MEDIUM,
        arguments: dict[str, Any] | None = None,
    ) -> HITLPendingResult:
        approval_id = str(uuid4())
        self.store.create_hitl_request(
            approval_id=approval_id,
            task_id=task_id,
            subtask_id=subtask_id,
            worker_id=worker_id,
            tool_name=tool_name,
            action_category=ActionCategory.SYSTEM_MUTATION.value,
            exact_command=exact_command,
            risk_level=risk_level.value,
            risk_summary=risk_summary,
            arguments=arguments or {},
        )
        self.store.add_log(
            level="WARNING",
            event_type="HITL_GATE_TRIGGERED",
            message=f"Paused SYSTEM_MUTATION [{tool_name}] awaiting approval: {exact_command}",
            task_id=task_id,
            subtask_id=subtask_id,
            worker_id=worker_id,
            metadata={
                "approval_id": approval_id,
                "tool_name": tool_name,
                "risk_level": risk_level.value,
                "exact_command": exact_command,
            },
        )
        return HITLPendingResult(
            approval_id=approval_id,
            status="PENDING_APPROVAL",
            tool_name=tool_name,
            action_category=ActionCategory.SYSTEM_MUTATION,
            exact_command=exact_command,
            risk_level=risk_level.value,
            risk_summary=risk_summary,
            message="Execution paused by HITL gatekeeper. Explicit user approval required.",
        )

    def approve_request(self, approval_id: str) -> dict[str, Any]:
        req = self.store.get_hitl_request(approval_id)
        if not req:
            raise KeyError(f"HITL request '{approval_id}' not found")
        if req["status"] != "PENDING_APPROVAL":
            return req

        tool_name = req["tool_name"]
        exact_command = req["exact_command"]
        arguments = req.get("arguments", {})

        if self.execution_mode == "live" and tool_name in self._executors:
            result = self._executors[tool_name](arguments)
            output = result.get("output", f"Executed: {exact_command}")
        elif self.execution_mode == "live" and platform.system() == "Windows":
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", exact_command],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            output = (proc.stdout or "") + (proc.stderr or "")
            output = output.strip() or f"Command exited with code {proc.returncode}"
        else:
            # Safe dry-run verification mode (default in .env.example)
            if tool_name in self._executors and arguments.get("allow_dry_run_executor"):
                result = self._executors[tool_name](arguments)
                output = result.get("output", "")
            else:
                output = (
                    f"[HITL APPROVED - DRY_RUN VERIFIED] Command authorized by user and logged: "
                    f"`{exact_command}`"
                )

        updated = self.store.resolve_hitl_request(
            approval_id=approval_id,
            status="APPROVED",
            execution_output=output,
        )
        self.store.add_log(
            level="INFO",
            event_type="HITL_APPROVED",
            message=f"User approved [{approval_id}]: {exact_command}",
            task_id=req["task_id"],
            subtask_id=req.get("subtask_id"),
            worker_id=req["worker_id"],
            metadata={"approval_id": approval_id, "execution_output": output},
        )
        return updated  # type: ignore[return-value]

    def reject_request(self, approval_id: str, reason: str = "Rejected by operator") -> dict[str, Any]:
        req = self.store.get_hitl_request(approval_id)
        if not req:
            raise KeyError(f"HITL request '{approval_id}' not found")
        if req["status"] != "PENDING_APPROVAL":
            return req

        output = f"[HITL REJECTED] Execution cancelled by user: {reason}"
        updated = self.store.resolve_hitl_request(
            approval_id=approval_id,
            status="REJECTED",
            execution_output=output,
        )
        self.store.add_log(
            level="WARNING",
            event_type="HITL_REJECTED",
            message=f"User rejected [{approval_id}]: {req['exact_command']} ({reason})",
            task_id=req["task_id"],
            subtask_id=req.get("subtask_id"),
            worker_id=req["worker_id"],
            metadata={"approval_id": approval_id, "reason": reason},
        )
        return updated  # type: ignore[return-value]
