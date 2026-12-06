"""Background recurring task scheduler daemon."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from agent_tasker.database import SQLiteStateStore
from agent_tasker.watchers.inbox_watcher import InboxFolderWatcher

if TYPE_CHECKING:
    from agent_tasker.agents.supervisor import SupervisorOrchestrator


class BackgroundSchedulerDaemon:
    """Manages recurring maintenance/monitoring tasks and inbox scanning in the background."""

    def __init__(
        self,
        *,
        store: SQLiteStateStore,
        orchestrator: SupervisorOrchestrator,
        inbox_watcher: InboxFolderWatcher,
        enabled: bool = True,
    ) -> None:
        self.store = store
        self.orchestrator = orchestrator
        self.inbox_watcher = inbox_watcher
        self.enabled = enabled
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._seed_default_jobs()

    def _seed_default_jobs(self) -> None:
        self.store.upsert_scheduled_job(
            job_id="job-weekly-win11-audit",
            name="Weekly Windows 10/11 Driver & Security Check",
            cron_description="Every 7 days (Read-Only OS, Winget/Choco & PnP Driver Audit)",
            interval_seconds=604800,
            goal="Audit Windows 10/11 system health, outdated winget/choco packages, and signed PnP device drivers.",
            enabled=True,
        )
        self.store.upsert_scheduled_job(
            job_id="job-daily-mcp-watch",
            name="Daily Official Docs & Ecosystem Watch",
            cron_description="Every 24 hours (Rate-limited Multi-Strategy Discovery)",
            interval_seconds=86400,
            goal="Research Model Context Protocol updates and map official documentation relationships.",
            enabled=True,
        )

    def create_job(
        self, *, name: str, interval_seconds: int, goal: str, cron_description: str = "Custom interval"
    ) -> dict[str, Any]:
        return self.store.upsert_scheduled_job(
            job_id=f"job-{str(uuid4())[:8]}",
            name=name,
            cron_description=cron_description,
            interval_seconds=max(60, int(interval_seconds)),
            goal=goal,
            enabled=True,
        )

    async def run_job_now(self, job_id: str) -> dict[str, Any]:
        jobs = {j["id"]: j for j in self.store.list_scheduled_jobs()}
        if job_id not in jobs:
            raise KeyError(f"Scheduled job '{job_id}' not found")
        job = jobs[job_id]
        self.store.add_log(
            level="INFO",
            event_type="SCHEDULER_JOB_TRIGGERED",
            message=f"Running scheduled job '{job['name']}'",
            worker_id="scheduler-daemon",
            metadata={"job_id": job_id},
        )
        task = await self.orchestrator.run_task(job["goal"])
        next_run = (
            datetime.now(timezone.utc) + timedelta(seconds=int(job["interval_seconds"]))
        ).isoformat()
        updated_job = self.store.update_scheduled_job_run(job_id, task["id"], next_run)
        return {"job": updated_job, "task": task}

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.inbox_watcher.scan_and_process_once()
                now = datetime.now(timezone.utc)
                for job in self.store.list_scheduled_jobs():
                    if not job["enabled"] or not job.get("next_run_at"):
                        continue
                    # Only auto-run jobs if they have previously run or were due > 10s ago and not just seeded
                    if job["run_count"] > 0:
                        due_at = datetime.fromisoformat(job["next_run_at"])
                        if due_at <= now:
                            await self.run_job_now(job["id"])
            except Exception as exc:
                self.store.add_log(
                    level="WARNING",
                    event_type="SCHEDULER_LOOP_ERROR",
                    message=f"Background watcher tick warning: {exc}",
                    worker_id="scheduler-daemon",
                )
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=15.0)
            except asyncio.TimeoutError:
                continue

    def start(self) -> None:
        if self.enabled and (self._task is None or self._task.done()):
            self._stop_event.clear()
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
