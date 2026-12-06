"""Human-in-the-Loop (HITL) execution gatekeeper blocking SYSTEM_MUTATION actions with pre-flight restore points."""

from __future__ import annotations

import platform
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.governor import SecretCredentialProxy
from agent_tasker.guardrails.restore_point import RestorePointManager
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
    sha256_checksum: str | None = None
    publisher_signature: str | None = None
    signature_verified: bool = False


MutationExecutor = Callable[[dict[str, Any]], dict[str, Any]]


class HITLGatekeeper:
    """
    Classifies tool execution into READ_ONLY (autonomous) vs SYSTEM_MUTATION (paused).
    Any SYSTEM_MUTATION tool call creates a PENDING_APPROVAL record in SQLite and blocks
    actual OS/file modification until explicitly approved via UI or CLI.
    On approval, unconditionally creates a Pre-Flight Restore Point before running the mutation.
    """

    def __init__(
        self,
        store: SQLiteStateStore,
        *,
        execution_mode: str = "dry_run",
        require_preflight_restore_point: bool = True,
        os_profile: str = "windows",
        restore_manager: RestorePointManager | None = None,
    ) -> None:
        self.store = store
        self.execution_mode = execution_mode
        self.require_preflight_restore_point = require_preflight_restore_point
        self.restore_manager = restore_manager or RestorePointManager(
            store=store, os_profile=os_profile, execution_mode=execution_mode
        )
        self._executors: dict[str, MutationExecutor] = {}
        self._lock = threading.RLock()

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
        sha256_checksum: str | None = None,
        publisher_signature: str | None = None,
        signature_verified: bool = False,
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
            sha256_checksum=sha256_checksum,
            publisher_signature=publisher_signature,
            signature_verified=signature_verified,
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
                "sha256_checksum": sha256_checksum,
                "signature_verified": signature_verified,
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
            sha256_checksum=sha256_checksum,
            publisher_signature=publisher_signature,
            signature_verified=signature_verified,
        )

    def _sync_linked_task_and_subtask(
        self,
        req: dict[str, Any],
        *,
        hitl_status: str,
        output: str,
        restore_point_id: str | None = None,
    ) -> None:
        subtask_id = req.get("subtask_id")
        if subtask_id:
            subtask = self.store.get_subtask(subtask_id)
            if subtask:
                merged_result = dict(subtask.get("result") or {})
                merged_result["hitl_resolution"] = {
                    "approval_id": req["id"],
                    "status": hitl_status,
                    "execution_output": output,
                    "restore_point_id": restore_point_id,
                }
                sub_status = "COMPLETED" if hitl_status == "APPROVED" else "FAILED"
                self.store.update_subtask(
                    subtask_id,
                    status=sub_status,
                    result=merged_result,
                    completed=True,
                )

        task = self.store.get_task(req["task_id"])
        if not task or task.get("status") != "WAITING_APPROVAL":
            return

        task_hitls = self.store.list_hitl_requests_for_task(req["task_id"])
        remaining_pending = sum(
            1
            for item in task_hitls
            if item["status"] in {"PENDING_APPROVAL", "EXECUTING", "REJECTING"}
        )
        summary = dict(task.get("summary") or {})
        summary["pending_hitl_approvals"] = remaining_pending
        if remaining_pending == 0:
            subtasks = task.get("subtasks") or []
            all_failed = bool(subtasks) and all(st["status"] == "FAILED" for st in subtasks)
            self.store.update_task(
                req["task_id"],
                status="FAILED" if all_failed else "COMPLETED",
                summary=summary,
            )
        else:
            self.store.update_task(req["task_id"], summary=summary)

    def approve_request(self, approval_id: str) -> dict[str, Any]:
        with self._lock:
            req = self.store.claim_hitl_request(
                approval_id, expected_status="PENDING_APPROVAL", new_status="EXECUTING"
            )
            if req is None:
                existing = self.store.get_hitl_request(approval_id)
                if not existing:
                    raise KeyError(f"HITL request '{approval_id}' not found")
                return existing

            tool_name = req["tool_name"]
            exact_command = req["exact_command"]
            arguments = req.get("arguments", {})

            # Step A: Pre-Flight Restore Point Hook before ANY SYSTEM_MUTATION executes
            restore_point_id: str | None = None
            rollback_command: str | None = None
            if self.require_preflight_restore_point:
                try:
                    rp = self.restore_manager.create_preflight_restore_point(
                        approval_id=approval_id,
                        task_id=req["task_id"],
                        tool_name=tool_name,
                        exact_command=exact_command,
                        arguments=arguments,
                    )
                    restore_point_id = rp["id"]
                    rollback_command = rp["rollback_command"]
                except Exception as exc:
                    self.store.reset_hitl_request_status(approval_id, "PENDING_APPROVAL")
                    self.store.add_log(
                        level="ERROR",
                        event_type="PREFLIGHT_RESTORE_POINT_FAILED",
                        message=f"Pre-flight restore point creation failed for [{approval_id}]: {exc}",
                        task_id=req["task_id"],
                        subtask_id=req.get("subtask_id"),
                        worker_id=req["worker_id"],
                        metadata={"approval_id": approval_id, "error": str(exc)},
                    )
                    raise RuntimeError(
                        f"Pre-flight restore point failed; mutation aborted: {exc}"
                    ) from exc

            # Step B: Execute mutation safely, handling non-zero codes and exceptions cleanly
            final_status = "APPROVED"
            output = ""
            try:
                if self.execution_mode == "live" and tool_name in self._executors:
                    result = self._executors[tool_name](arguments)
                    output = str(result.get("output", f"Executed: {exact_command}"))
                elif self.execution_mode == "live" and platform.system() == "Windows":
                    proc = subprocess.run(
                        ["powershell", "-NoProfile", "-Command", exact_command],
                        capture_output=True,
                        text=True,
                        timeout=120,
                        check=False,
                    )
                    raw_out = ((proc.stdout or "") + (proc.stderr or "")).strip()
                    if proc.returncode != 0:
                        final_status = "FAILED"
                        output = (
                            f"[EXECUTION FAILED exit={proc.returncode}] {raw_out}"
                            if raw_out
                            else f"[EXECUTION FAILED] Command exited with code {proc.returncode}"
                        )
                    else:
                        output = raw_out or f"Command exited with code {proc.returncode}"
                else:
                    if tool_name in self._executors and arguments.get("allow_dry_run_executor"):
                        result = self._executors[tool_name](arguments)
                        output = str(result.get("output", ""))
                    else:
                        output = (
                            f"[HITL APPROVED - DRY_RUN VERIFIED] Pre-flight restore point "
                            f"[{restore_point_id[:8] if restore_point_id else 'none'}] created. "
                            f"Command authorized: `{exact_command}`"
                        )
            except Exception as exc:
                final_status = "FAILED"
                output = f"[EXECUTION FAILED] {exc}"

            safe_output = SecretCredentialProxy.redact_secrets(output)

            # Step C: Persist final status & sync linked subtask/task state
            updated = self.store.resolve_hitl_request(
                approval_id=approval_id,
                status=final_status,
                execution_output=safe_output,
                restore_point_id=restore_point_id,
                rollback_command=rollback_command,
            )
            self.store.add_log(
                level="INFO" if final_status == "APPROVED" else "ERROR",
                event_type="HITL_APPROVED" if final_status == "APPROVED" else "HITL_EXECUTION_FAILED",
                message=(
                    f"User approved [{approval_id}]: {exact_command}"
                    if final_status == "APPROVED"
                    else f"Approved mutation [{approval_id}] failed: {safe_output[:160]}"
                ),
                task_id=req["task_id"],
                subtask_id=req.get("subtask_id"),
                worker_id=req["worker_id"],
                metadata={
                    "approval_id": approval_id,
                    "status": final_status,
                    "restore_point_id": restore_point_id,
                    "rollback_command": rollback_command,
                    "execution_output": safe_output,
                },
            )
            self._sync_linked_task_and_subtask(
                req,
                hitl_status=final_status,
                output=safe_output,
                restore_point_id=restore_point_id,
            )
            return updated  # type: ignore[return-value]

    def reject_request(self, approval_id: str, reason: str = "Rejected by operator") -> dict[str, Any]:
        with self._lock:
            req = self.store.claim_hitl_request(
                approval_id, expected_status="PENDING_APPROVAL", new_status="REJECTING"
            )
            if req is None:
                existing = self.store.get_hitl_request(approval_id)
                if not existing:
                    raise KeyError(f"HITL request '{approval_id}' not found")
                return existing

            safe_reason = SecretCredentialProxy.redact_secrets(str(reason or "Rejected by operator"))
            output = f"[HITL REJECTED] Execution cancelled by user: {safe_reason}"
            updated = self.store.resolve_hitl_request(
                approval_id=approval_id,
                status="REJECTED",
                execution_output=output,
            )
            self.store.add_log(
                level="WARNING",
                event_type="HITL_REJECTED",
                message=f"User rejected [{approval_id}]: {req['exact_command']} ({safe_reason})",
                task_id=req["task_id"],
                subtask_id=req.get("subtask_id"),
                worker_id=req["worker_id"],
                metadata={"approval_id": approval_id, "reason": safe_reason},
            )
            self._sync_linked_task_and_subtask(
                req,
                hitl_status="REJECTED",
                output=output,
            )
            return updated  # type: ignore[return-value]

    def rollback_request(self, approval_id: str) -> dict[str, Any]:
        req = self.store.get_hitl_request(approval_id)
        if not req:
            raise KeyError(f"HITL request '{approval_id}' not found")
        restore_id = req.get("restore_point_id")
        if not restore_id:
            raise ValueError(f"HITL request '{approval_id}' has no linked pre-flight restore point")
        return self.restore_manager.execute_rollback(restore_id)
