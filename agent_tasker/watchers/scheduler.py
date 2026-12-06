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
        self._running_jobs: set[str] = set()
        self._seed_default_jobs()

    def _seed_default_jobs(self) -> None:
        now = datetime.now(timezone.utc)
        self.store.upsert_scheduled_job(
            job_id="job-weekly-win11-audit",
            name="Weekly Windows 10/11 Driver & Security Check",
            cron_description="Every 7 days (Read-Only OS, Winget/Choco & PnP Driver Audit)",
            interval_seconds=604800,
            goal="Audit Windows 10/11 system health, outdated winget/choco packages, and signed PnP device drivers.",
            enabled=True,
            next_run_at=(now + timedelta(seconds=604800)).isoformat(),
        )
        self.store.upsert_scheduled_job(
            job_id="job-daily-mcp-watch",
            name="Daily Official Docs & Ecosystem Watch",
            cron_description="Every 24 hours (Rate-limited Multi-Strategy Discovery)",
            interval_seconds=86400,
            goal="Research Model Context Protocol updates and map official documentation relationships.",
            enabled=True,
            next_run_at=(now + timedelta(seconds=86400)).isoformat(),
        )

    def create_job(
        self, *, name: str, interval_seconds: int, goal: str, cron_description: str = "Custom interval"
    ) -> dict[str, Any]:
        safe_interval = max(60, int(interval_seconds))
        next_run = (datetime.now(timezone.utc) + timedelta(seconds=safe_interval)).isoformat()
        return self.store.upsert_scheduled_job(
            job_id=f"job-{str(uuid4())[:8]}",
            name=name,
            cron_description=cron_description,
            interval_seconds=safe_interval,
            goal=goal,
            enabled=True,
            next_run_at=next_run,
        )

    async def run_job_now(self, job_id: str) -> dict[str, Any]:
        jobs = {j["id"]: j for j in self.store.list_scheduled_jobs()}
        if job_id not in jobs:
            raise KeyError(f"Scheduled job '{job_id}' not found")
        if job_id in self._running_jobs:
            raise RuntimeError(f"Scheduled job '{job_id}' is already running")

        job = jobs[job_id]
        self._running_jobs.add(job_id)
        try:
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
        finally:
            self._running_jobs.discard(job_id)

    async def run_pending_cycle(self) -> None:
        """Execute one inbox scan and run any due enabled scheduled jobs."""
        await asyncio.to_thread(self.inbox_watcher.scan_and_process_once)
        now = datetime.now(timezone.utc)
        for job in self.store.list_scheduled_jobs():
            if not job["enabled"] or not job.get("next_run_at"):
                continue
            if job["id"] in self._running_jobs:
                continue
            due_at = datetime.fromisoformat(job["next_run_at"])
            if due_at.tzinfo is None:
                due_at = due_at.replace(tzinfo=timezone.utc)
            if due_at <= now:
                await self.run_job_now(job["id"])

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.run_pending_cycle()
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
            self._stop_event = asyncio.Event()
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
