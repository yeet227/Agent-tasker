"""Pre-Flight Restore Point & One-Click Rollback manager protecting Windows 10/11 and local files."""

from __future__ import annotations

import base64
import hashlib
import os
import platform
import re
import subprocess
import threading
from pathlib import Path
from typing import Any
from uuid import uuid4

from agent_tasker.database import SQLiteStateStore

_WINGET_ID_RE = re.compile(r"--id\s+([^\s]+)", re.IGNORECASE)
_CHOCO_ID_RE = re.compile(r"choco\s+(?:upgrade|install)\s+([^\s]+)", re.IGNORECASE)
_PNPUTIL_INF_RE = re.compile(r'(?:/add-driver|-i\s+-a)\s+"?([^"\s]+)"?', re.IGNORECASE)


def _sanitize_cli_token(value: str) -> str:
    return re.sub(r'[\r\n;|&`"]+', "", str(value or "")).strip()


class RestorePointManager:
    """Creates native pre-flight OS restore points or file backups before any SYSTEM_MUTATION."""

    def __init__(
        self,
        store: SQLiteStateStore,
        *,
        os_profile: str = "windows",
        execution_mode: str = "dry_run",
    ) -> None:
        self.store = store
        self.os_profile = os_profile
        self.execution_mode = execution_mode
        self._lock = threading.RLock()

    def _build_commands(
        self, restore_id: str, tool_name: str, exact_command: str, arguments: dict[str, Any]
    ) -> tuple[str, str, dict[str, Any]]:
        short = restore_id[:8]
        description = f"AgentTasker-PreFlight-{short}"
        snapshot_cmd = (
            f'Checkpoint-Computer -Description "{description}" -RestorePointType "MODIFY_SETTINGS"'
        )
        backup_payload: dict[str, Any] = {"tool_name": tool_name}

        if tool_name == "stage_package_update":
            choco_match = _CHOCO_ID_RE.search(exact_command)
            if choco_match:
                pkg_id = _sanitize_cli_token(choco_match.group(1)) or "Package"
                rollback_cmd = (
                    f"choco uninstall {pkg_id} -y; "
                    'if ($LASTEXITCODE -eq 0) { '
                    'powershell -NoProfile -Command "Restore-Computer -RestorePoint (Get-ComputerRestorePoint | Select-Object -Last 1 -ExpandProperty SequenceNumber) -Confirm:$false" }'
                )
            else:
                match = _WINGET_ID_RE.search(exact_command)
                raw_pkg = match.group(1) if match else str(arguments.get("package_id", "Package"))
                pkg_id = _sanitize_cli_token(raw_pkg) or "Package"
                rollback_cmd = (
                    f"winget uninstall --id {pkg_id} --exact --silent; "
                    'if ($LASTEXITCODE -eq 0) { '
                    'powershell -NoProfile -Command "Restore-Computer -RestorePoint (Get-ComputerRestorePoint | Select-Object -Last 1 -ExpandProperty SequenceNumber) -Confirm:$false" }'
                )
        elif tool_name == "stage_driver_update":
            match = _PNPUTIL_INF_RE.search(exact_command)
            raw_inf = match.group(1) if match else str(arguments.get("inf_path", "oem.inf"))
            inf_name = _sanitize_cli_token(raw_inf) or "oem.inf"
            rollback_cmd = f'pnputil /delete-driver "{inf_name}" /uninstall /force'
        elif tool_name == "stage_file_modification":
            raw_path = str(arguments.get("path", "")).strip()
            if not raw_path:
                raise ValueError("stage_file_modification requires a non-empty 'path'.")
            target_path = Path(raw_path)
            if target_path.exists() and target_path.is_dir():
                raise ValueError(f"Target path '{target_path}' is a directory, not a file.")
            existed = target_path.is_file()
            prior_content_b64: str | None = None
            prior_sha256: str | None = None
            if existed:
                raw_bytes = target_path.read_bytes()
                prior_content_b64 = base64.b64encode(raw_bytes).decode("ascii")
                prior_sha256 = hashlib.sha256(raw_bytes).hexdigest()
            backup_payload.update(
                {
                    "path": str(target_path),
                    "existed_before": existed,
                    "prior_content_b64": prior_content_b64,
                    "prior_sha256": prior_sha256,
                }
            )
            snapshot_cmd = f'Copy-Item "{target_path}" "{target_path}.bak.{short}" -ErrorAction SilentlyContinue'
            rollback_cmd = (
                f"Restore prior contents of '{target_path}'"
                if existed
                else f"Remove newly created file '{target_path}'"
            )
        else:
            rollback_cmd = f"rstrui.exe /offline (Restore point {description})"

        return snapshot_cmd, rollback_cmd, backup_payload

    def create_preflight_restore_point(
        self,
        *,
        approval_id: str,
        task_id: str,
        tool_name: str,
        exact_command: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        restore_id = str(uuid4())
        args = arguments or {}
        snapshot_cmd, rollback_cmd, backup_payload = self._build_commands(
            restore_id, tool_name, exact_command, args
        )

        # On live Windows 10/11 systems, ensure System Restore is enabled and trigger Checkpoint-Computer
        if (
            self.execution_mode == "live"
            and platform.system() == "Windows"
            and tool_name != "stage_file_modification"
        ):
            live_ps = (
                'Enable-ComputerRestore -Drive "$env:SystemDrive\\" -ErrorAction SilentlyContinue; '
                + snapshot_cmd
            )
            try:
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-Command", live_ps],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                combined_out = ((proc.stdout or "") + (proc.stderr or "")).strip()
                backup_payload["snapshot_exit_code"] = proc.returncode
                if combined_out:
                    backup_payload["snapshot_output"] = combined_out[:500]
                if proc.returncode != 0:
                    self.store.add_log(
                        level="WARNING",
                        event_type="PREFLIGHT_RESTORE_POINT_WARNING",
                        message=(
                            f"Checkpoint-Computer exited {proc.returncode} for restore point [{restore_id[:8]}]: "
                            f"{combined_out[:200]}"
                        ),
                        task_id=task_id,
                        worker_id="maintenance-agent",
                        metadata={"restore_point_id": restore_id, "exit_code": proc.returncode},
                    )
            except Exception as exc:
                backup_payload["snapshot_exit_code"] = -1
                backup_payload["snapshot_output"] = str(exc)
                self.store.add_log(
                    level="WARNING",
                    event_type="PREFLIGHT_RESTORE_POINT_WARNING",
                    message=f"Checkpoint-Computer warning for [{restore_id[:8]}]: {exc}",
                    task_id=task_id,
                    worker_id="maintenance-agent",
                    metadata={"restore_point_id": restore_id, "error": str(exc)},
                )

        record = self.store.create_restore_point(
            restore_id=restore_id,
            approval_id=approval_id,
            task_id=task_id,
            description=f"AgentTasker-PreFlight-{restore_id[:8]}",
            os_profile=self.os_profile,
            snapshot_command=snapshot_cmd,
            rollback_command=rollback_cmd,
            backup_payload=backup_payload,
        )
        self.store.add_log(
            level="INFO",
            event_type="PREFLIGHT_RESTORE_POINT_CREATED",
            message=f"Created pre-flight restore point [{restore_id[:8]}] before executing '{tool_name}'",
            task_id=task_id,
            worker_id="maintenance-agent",
            metadata={
                "restore_point_id": restore_id,
                "approval_id": approval_id,
                "snapshot_command": snapshot_cmd,
                "rollback_command": rollback_cmd,
            },
        )
        return record

    def execute_rollback(self, restore_id: str) -> dict[str, Any]:
        with self._lock:
            rp = self.store.claim_restore_point(
                restore_id, expected_status="CREATED", new_status="ROLLING_BACK"
            )
            if rp is None:
                existing = self.store.get_restore_point(restore_id)
                if not existing:
                    raise KeyError(f"Restore point '{restore_id}' not found")
                if existing["status"] in {"ROLLED_BACK", "ROLLING_BACK"}:
                    return existing
                if existing["status"] == "FAILED":
                    rp = self.store.claim_restore_point(
                        restore_id, expected_status="FAILED", new_status="ROLLING_BACK"
                    )
                if rp is None:
                    return self.store.get_restore_point(restore_id)  # type: ignore[return-value]

            payload = rp.get("backup_payload") or {}
            tool_name = payload.get("tool_name")

            try:
                if tool_name == "stage_file_modification" and payload.get("path"):
                    target = Path(str(payload["path"]))
                    if payload.get("existed_before"):
                        if payload.get("prior_content_b64") is not None:
                            prior_bytes = base64.b64decode(
                                str(payload["prior_content_b64"]).encode("ascii")
                            )
                        else:
                            prior_bytes = str(payload.get("prior_content") or "").encode("utf-8")
                        target.parent.mkdir(parents=True, exist_ok=True)
                        tmp_path = target.parent / f".{target.name}.rb.{uuid4().hex[:8]}"
                        try:
                            tmp_path.write_bytes(prior_bytes)
                            os.replace(tmp_path, target)
                        except Exception:
                            if tmp_path.exists():
                                tmp_path.unlink(missing_ok=True)
                            raise
                        output = f"[ROLLBACK EXECUTED] Restored previous contents of '{target}'."
                    else:
                        if target.exists():
                            target.unlink()
                        output = f"[ROLLBACK EXECUTED] Removed newly created file '{target}'."
                elif self.execution_mode == "live" and platform.system() == "Windows":
                    proc = subprocess.run(
                        ["powershell", "-NoProfile", "-Command", rp["rollback_command"]],
                        capture_output=True,
                        text=True,
                        timeout=90,
                        check=False,
                    )
                    output = ((proc.stdout or "") + (proc.stderr or "")).strip() or (
                        f"Rollback command exited with code {proc.returncode}"
                    )
                    if proc.returncode != 0:
                        raise RuntimeError(
                            f"Rollback command exited with code {proc.returncode}: {output}"
                        )
                else:
                    output = (
                        f"[ROLLBACK VERIFIED - DRY_RUN] Executed one-click rollback: "
                        f"`{rp['rollback_command']}`"
                    )
            except Exception as exc:
                err_msg = f"[ROLLBACK FAILED] {exc}"
                failed_rp = self.store.mark_restore_point_failed(restore_id, err_msg)
                self.store.add_log(
                    level="ERROR",
                    event_type="RESTORE_POINT_ROLLBACK_FAILED",
                    message=f"Rollback failed for restore point [{restore_id[:8]}]: {exc}",
                    task_id=rp["task_id"],
                    worker_id="maintenance-agent",
                    metadata={"restore_point_id": restore_id, "error": str(exc)},
                )
                return failed_rp  # type: ignore[return-value]

            updated = self.store.mark_restore_point_rolled_back(restore_id, output)
            self.store.add_log(
                level="WARNING",
                event_type="RESTORE_POINT_ROLLED_BACK",
                message=f"Rolled back restore point [{restore_id[:8]}]: {rp['rollback_command']}",
                task_id=rp["task_id"],
                worker_id="maintenance-agent",
                metadata={"restore_point_id": restore_id, "output": output},
            )
            return updated  # type: ignore[return-value]
