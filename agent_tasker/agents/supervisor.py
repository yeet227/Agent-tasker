"""LangGraph Supervisor-Worker orchestration engine with lateral task spreading and adaptive fallback."""

from __future__ import annotations

import asyncio
import re
from typing import Any, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph

from agent_tasker.agents.llm_client import LLMClient
from agent_tasker.config import Settings
from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.ethics import EthicalBoundaryViolation, EthicalGuardrailEngine
from agent_tasker.guardrails.hitl import HITLGatekeeper
from agent_tasker.guardrails.rate_limiter import OutboundRequestManager
from agent_tasker.schemas import (
    SubtaskSpecSchema,
    SubtaskStatus,
    TaskStatus,
    WorkerResultSchema,
)
from agent_tasker.tools.mcp_registry import (
    MCPToolRegistry,
    ToolExecutionContext,
    build_default_registry,
)

_URL_RE = re.compile(r"https?://[^\s<>'\"`]+", re.IGNORECASE)


class SupervisorState(TypedDict, total=False):
    task_id: str
    goal: str
    blocked: bool
    block_reason: str
    subtasks: list[dict[str, Any]]
    worker_results: list[dict[str, Any]]
    final_summary: dict[str, Any]


class SupervisorOrchestrator:
    """
    LangGraph-backed Supervisor Agent coordinating parallel Worker Agents via MCP tools,
    enforcing concurrency caps, adaptive fallback reasoning, and HITL safety gates.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        store: SQLiteStateStore | None = None,
        request_manager: OutboundRequestManager | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.store = store or SQLiteStateStore(self.settings.ensure_db_dir())
        self.ethics = EthicalGuardrailEngine(store=self.store)
        self.request_manager = request_manager or OutboundRequestManager(
            rate_limit_seconds=self.settings.per_domain_rate_limit_seconds,
            user_agent=self.settings.user_agent,
            strict_robots_txt=self.settings.strict_robots_txt,
            max_backoff_retries=self.settings.max_backoff_retries,
            backoff_base_seconds=self.settings.backoff_base_seconds,
            timeout_seconds=self.settings.http_timeout_seconds,
            store=self.store,
        )
        self.hitl = HITLGatekeeper(
            store=self.store, execution_mode=self.settings.hitl_execution_mode
        )
        self.registry: MCPToolRegistry = build_default_registry(
            settings=self.settings,
            store=self.store,
            request_manager=self.request_manager,
            ethics=self.ethics,
            hitl=self.hitl,
        )
        self.llm = LLMClient(self.settings)
        self._graph = self._build_graph()

    def _build_graph(self):
        builder = StateGraph(SupervisorState)
        builder.add_node("ethics_check", self._ethics_check_node)
        builder.add_node("decompose_goal", self._decompose_goal_node)
        builder.add_node("dispatch_workers", self._dispatch_workers_node)
        builder.add_node("aggregate_results", self._aggregate_results_node)

        builder.add_edge(START, "ethics_check")
        builder.add_conditional_edges(
            "ethics_check",
            lambda state: "blocked" if state.get("blocked") else "proceed",
            {"blocked": END, "proceed": "decompose_goal"},
        )
        builder.add_edge("decompose_goal", "dispatch_workers")
        builder.add_edge("dispatch_workers", "aggregate_results")
        builder.add_edge("aggregate_results", END)
        return builder.compile()

    async def _ethics_check_node(self, state: SupervisorState) -> SupervisorState:
        task_id = state["task_id"]
        goal = state["goal"]
        try:
            self.ethics.validate_text(goal, task_id=task_id, worker_id="supervisor")
            self.store.update_task(task_id, status=TaskStatus.RUNNING.value)
            self.store.add_log(
                level="INFO",
                event_type="SUPERVISOR_ETHICS_PASS",
                message="Goal cleared hardcoded ethical & legal guardrails.",
                task_id=task_id,
                worker_id="supervisor",
            )
            return {"blocked": False}
        except EthicalBoundaryViolation as exc:
            summary = {
                "headline": f"Blocked by Ethical Guardrail [{exc.category}]",
                "reason": exc.reason,
                "report_markdown": f"## Task Blocked\n\n**Category:** `{exc.category}`\n\n{exc.reason}",
            }
            self.store.update_task(task_id, status=TaskStatus.BLOCKED.value, summary=summary)
            return {"blocked": True, "block_reason": str(exc), "final_summary": summary}

    def _heuristic_decompose(self, task_id: str, goal: str) -> list[SubtaskSpecSchema]:
        lowered = goal.lower()
        urls = _URL_RE.findall(goal)
        specs: list[SubtaskSpecSchema] = []

        wants_system = any(
            kw in lowered
            for kw in (
                "system",
                "driver",
                "winget",
                "package",
                "os",
                "windows",
                "health",
                "update",
                "upgrade",
                "audit",
                "fwupdmgr",
                "apt",
            )
        )
        wants_map = any(
            kw in lowered for kw in ("map", "crawl", "graph", "link", "topology", "relationship")
        )
        wants_research = any(
            kw in lowered
            for kw in ("research", "search", "find", "report", "read", "pdf", "doc", "summary", "explain")
        )
        wants_mutation = any(
            kw in lowered
            for kw in ("update", "upgrade", "install", "apply", "patch", "fix", "stage", "write")
        )

        # 1. Explicit URLs spread laterally across WebResearcher & LinkMapper
        for idx, url in enumerate(urls):
            if wants_map or len(urls) == 1 and "link" in lowered:
                specs.append(
                    SubtaskSpecSchema(
                        task_id=task_id,
                        worker_type="link_mapper",
                        title=f"Map domain links: {url}",
                        tool_name="map_domain_links",
                        arguments={"url": url, "max_pages": 3},
                    )
                )
            if wants_research or not wants_map or idx == 0:
                specs.append(
                    SubtaskSpecSchema(
                        task_id=task_id,
                        worker_type="web_researcher",
                        title=f"Extract & analyze: {url}",
                        tool_name="search_and_extract_web",
                        arguments={"query": goal, "url": url},
                    )
                )

        # 2. Topic research if no URL was provided
        if not urls and wants_research:
            specs.append(
                SubtaskSpecSchema(
                    task_id=task_id,
                    worker_type="web_researcher",
                    title=f"Web research: {goal[:60]}",
                    tool_name="search_and_extract_web",
                    arguments={"query": goal},
                )
            )

        # 3. Domain link mapping if requested without explicit URL
        if not urls and wants_map:
            seed = (
                "https://learn.microsoft.com/en-us/windows/package-manager/winget/"
                if "windows" in lowered or "winget" in lowered
                else "https://example.com"
            )
            specs.append(
                SubtaskSpecSchema(
                    task_id=task_id,
                    worker_type="link_mapper",
                    title=f"Map link topology: {seed}",
                    tool_name="map_domain_links",
                    arguments={"url": seed, "max_pages": 2},
                )
            )

        # 4. System & Driver Inspection lateral subtasks
        if wants_system:
            specs.append(
                SubtaskSpecSchema(
                    task_id=task_id,
                    worker_type="system_inspector",
                    title="Inspect Windows 11 OS health & telemetry",
                    tool_name="inspect_os_health",
                    arguments={},
                )
            )
            specs.append(
                SubtaskSpecSchema(
                    task_id=task_id,
                    worker_type="system_inspector",
                    title="Audit installed packages (winget/native)",
                    tool_name="inspect_installed_packages",
                    arguments={},
                )
            )
            specs.append(
                SubtaskSpecSchema(
                    task_id=task_id,
                    worker_type="system_inspector",
                    title="Audit signed PnP device drivers (pnputil)",
                    tool_name="inspect_device_drivers",
                    arguments={},
                )
            )

        # 5. If mutations were requested (e.g., update packages/drivers), stage them through HITL
        if wants_mutation and wants_system:
            if "driver" in lowered:
                specs.append(
                    SubtaskSpecSchema(
                        task_id=task_id,
                        worker_type="system_inspector",
                        title="Stage Intel Wi-Fi 6E driver update (HITL gated)",
                        tool_name="stage_driver_update",
                        arguments={
                            "device_name": "Intel(R) Wi-Fi 6E AX211 160MHz",
                            "inf_path": r"C:\Drivers\IntelWiFi\Netwtw6e.inf",
                        },
                    )
                )
            if any(k in lowered for k in ("package", "winget", "upgrade", "update", "software")):
                specs.append(
                    SubtaskSpecSchema(
                        task_id=task_id,
                        worker_type="system_inspector",
                        title="Stage Microsoft.PowerToys winget upgrade (HITL gated)",
                        tool_name="stage_package_update",
                        arguments={
                            "package_id": "Microsoft.PowerToys",
                            "version": "0.86.0",
                        },
                    )
                )

        # 6. Fallback general decomposition so even arbitrary plain-English prompts spawn lateral workers
        if not specs:
            specs = [
                SubtaskSpecSchema(
                    task_id=task_id,
                    worker_type="web_researcher",
                    title=f"Research topic: {goal[:60]}",
                    tool_name="search_and_extract_web",
                    arguments={"query": goal},
                ),
                SubtaskSpecSchema(
                    task_id=task_id,
                    worker_type="system_inspector",
                    title="Check local system readiness & health",
                    tool_name="inspect_os_health",
                    arguments={},
                ),
            ]

        return specs

    async def _decompose_goal_node(self, state: SupervisorState) -> SupervisorState:
        task_id = state["task_id"]
        goal = state["goal"]

        llm_plan = await self.llm.complete_json(
            system_prompt=(
                "You are the SupervisorAgent of Agent-Tasker. Decompose the user goal into independent "
                "parallel subtasks JSON: {\"subtasks\": [{\"worker_type\": \"web_researcher|link_mapper|system_inspector\", "
                "\"title\": \"...\", \"tool_name\": \"search_and_extract_web|map_domain_links|inspect_os_health|"
                "inspect_installed_packages|inspect_device_drivers|stage_package_update|stage_driver_update\", "
                "\"arguments\": {}}]}. Only choose registered tool names."
            ),
            user_prompt=goal,
        )

        specs: list[SubtaskSpecSchema] = []
        valid_tools = {t["name"] for t in self.registry.list_tools()}
        if llm_plan and isinstance(llm_plan.get("subtasks"), list):
            for raw in llm_plan["subtasks"][:8]:
                t_name = raw.get("tool_name")
                w_type = raw.get("worker_type")
                if t_name in valid_tools and w_type in {"web_researcher", "link_mapper", "system_inspector"}:
                    specs.append(
                        SubtaskSpecSchema(
                            task_id=task_id,
                            worker_type=w_type,
                            title=str(raw.get("title") or t_name),
                            tool_name=t_name,
                            arguments=dict(raw.get("arguments") or {}),
                        )
                    )

        if not specs:
            specs = self._heuristic_decompose(task_id, goal)

        for idx, spec in enumerate(specs, start=1):
            worker_id = f"worker-{spec.worker_type}-{idx}-{spec.subtask_id[:6]}"
            self.store.create_subtask(
                subtask_id=spec.subtask_id,
                task_id=task_id,
                worker_type=spec.worker_type,
                title=spec.title,
                tool_name=spec.tool_name,
                arguments=spec.arguments,
                assigned_worker_id=worker_id,
                status=SubtaskStatus.PENDING.value,
            )

        self.store.add_log(
            level="INFO",
            event_type="SUPERVISOR_PLAN_CREATED",
            message=f"Supervisor decomposed goal into {len(specs)} parallel subtask(s) (cap={self.settings.max_concurrent_workers})",
            task_id=task_id,
            worker_id="supervisor",
            metadata={"subtask_count": len(specs)},
        )
        return {"subtasks": [s.model_dump() for s in specs]}

    async def _dispatch_workers_node(self, state: SupervisorState) -> SupervisorState:
        task_id = state["task_id"]
        subtasks_raw = state.get("subtasks", [])
        semaphore = asyncio.Semaphore(self.settings.max_concurrent_workers)

        existing_rows = {row["id"]: row for row in self.store.list_subtasks(task_id)}

        async def run_one(spec_dict: dict[str, Any]) -> dict[str, Any]:
            spec = SubtaskSpecSchema(**spec_dict)
            worker_id = (
                existing_rows.get(spec.subtask_id, {}).get("assigned_worker_id")
                or f"worker-{spec.worker_type}-{spec.subtask_id[:6]}"
            )
            async with semaphore:
                self.store.update_subtask(spec.subtask_id, status=SubtaskStatus.RUNNING.value)
                self.store.add_log(
                    level="INFO",
                    event_type="WORKER_STARTED",
                    message=f"{worker_id} started subtask: {spec.title}",
                    task_id=task_id,
                    subtask_id=spec.subtask_id,
                    worker_id=worker_id,
                )
                ctx = ToolExecutionContext(
                    task_id=task_id, subtask_id=spec.subtask_id, worker_id=worker_id
                )
                try:
                    call_args = dict(spec.arguments)
                    if spec.tool_name == "search_and_extract_web" and spec.fallback_targets:
                        call_args.setdefault("fallback_targets", spec.fallback_targets)

                    outcome = await self.registry.call_tool(spec.tool_name, call_args, context=ctx)
                    if outcome.get("hitl_blocked"):
                        approval = outcome["approval"]
                        res = WorkerResultSchema(
                            subtask_id=spec.subtask_id,
                            worker_id=worker_id,
                            worker_type=spec.worker_type,
                            title=spec.title,
                            status=SubtaskStatus.WAITING_APPROVAL,
                            output={
                                "summary": f"Paused at HITL gate: `{approval['exact_command']}`",
                                "approval": approval,
                            },
                            hitl_request_ids=[approval["approval_id"]],
                        )
                        self.store.update_subtask(
                            spec.subtask_id,
                            status=SubtaskStatus.WAITING_APPROVAL.value,
                            result=res.model_dump(),
                            completed=False,
                        )
                        return res.model_dump()

                    tool_result = outcome.get("result", {})
                    fallback_hist = list(tool_result.get("fallback_history") or [])
                    res = WorkerResultSchema(
                        subtask_id=spec.subtask_id,
                        worker_id=worker_id,
                        worker_type=spec.worker_type,
                        title=spec.title,
                        status=SubtaskStatus.COMPLETED,
                        output=tool_result,
                        fallback_used=bool(tool_result.get("fallback_used", False)),
                        fallback_history=fallback_hist,
                    )
                    self.store.update_subtask(
                        spec.subtask_id,
                        status=SubtaskStatus.COMPLETED.value,
                        result=res.model_dump(),
                        fallback_attempts=len(fallback_hist),
                        completed=True,
                    )
                    self.store.add_log(
                        level="INFO",
                        event_type="WORKER_COMPLETED",
                        message=f"{worker_id} completed '{spec.title}'",
                        task_id=task_id,
                        subtask_id=spec.subtask_id,
                        worker_id=worker_id,
                        metadata={"fallback_used": res.fallback_used},
                    )
                    return res.model_dump()

                except Exception as exc:
                    err_res = WorkerResultSchema(
                        subtask_id=spec.subtask_id,
                        worker_id=worker_id,
                        worker_type=spec.worker_type,
                        title=spec.title,
                        status=SubtaskStatus.FAILED,
                        output={"error": str(exc), "summary": f"Failed: {exc}"},
                    )
                    self.store.update_subtask(
                        spec.subtask_id,
                        status=SubtaskStatus.FAILED.value,
                        result=err_res.model_dump(),
                        completed=True,
                    )
                    self.store.add_log(
                        level="ERROR",
                        event_type="WORKER_FAILED",
                        message=f"{worker_id} failed '{spec.title}': {exc}",
                        task_id=task_id,
                        subtask_id=spec.subtask_id,
                        worker_id=worker_id,
                    )
                    return err_res.model_dump()

        results = await asyncio.gather(*(run_one(s) for s in subtasks_raw))
        return {"worker_results": list(results)}

    async def _aggregate_results_node(self, state: SupervisorState) -> SupervisorState:
        task_id = state["task_id"]
        results = state.get("worker_results", [])

        has_waiting = any(r.get("status") == SubtaskStatus.WAITING_APPROVAL.value for r in results)
        all_failed = bool(results) and all(
            r.get("status") == SubtaskStatus.FAILED.value for r in results
        )
        final_status = (
            TaskStatus.WAITING_APPROVAL.value
            if has_waiting
            else (TaskStatus.FAILED.value if all_failed else TaskStatus.COMPLETED.value)
        )

        report_sections = [f"## Task Synthesis: {state['goal']}"]
        all_sources: list[str] = []
        hitl_ids: list[str] = []
        fallback_count = 0

        for r in results:
            out = r.get("output", {})
            if r.get("fallback_used"):
                fallback_count += 1
            for src in out.get("sources", []):
                if src not in all_sources:
                    all_sources.append(src)
            hitl_ids.extend(r.get("hitl_request_ids", []))
            report_sections.append(f"### [{r['worker_type']}] {r['title']} ({r['status']})")
            report_sections.append(out.get("summary") or "Completed.")

        summary = {
            "worker_count": len(results),
            "fallback_recoveries": fallback_count,
            "pending_hitl_approvals": len(hitl_ids),
            "hitl_request_ids": hitl_ids,
            "sources": all_sources,
            "report_markdown": "\n\n".join(report_sections),
        }
        self.store.update_task(task_id, status=final_status, summary=summary)
        self.store.add_log(
            level="INFO",
            event_type="SUPERVISOR_AGGREGATED",
            message=f"Supervisor aggregated {len(results)} worker result(s); task status={final_status}",
            task_id=task_id,
            worker_id="supervisor",
            metadata={"status": final_status, "hitl_pending": len(hitl_ids)},
        )
        return {"final_summary": summary}

    async def run_task(
        self,
        goal: str,
        *,
        preplanned_subtasks: list[SubtaskSpecSchema] | None = None,
    ) -> dict[str, Any]:
        """Run a goal end-to-end through the LangGraph Supervisor-Worker state machine."""
        task_id = str(uuid4())
        self.store.create_task(
            task_id=task_id,
            goal=goal,
            status=TaskStatus.PENDING.value,
            max_concurrency=self.settings.max_concurrent_workers,
        )

        if preplanned_subtasks is not None:
            # Validate ethics first, then execute supplied subtasks directly via worker dispatch
            try:
                self.ethics.validate_text(goal, task_id=task_id, worker_id="supervisor")
                self.store.update_task(task_id, status=TaskStatus.RUNNING.value)
                for idx, spec in enumerate(preplanned_subtasks, start=1):
                    spec.task_id = task_id
                    worker_id = f"worker-{spec.worker_type}-{idx}-{spec.subtask_id[:6]}"
                    self.store.create_subtask(
                        subtask_id=spec.subtask_id,
                        task_id=task_id,
                        worker_type=spec.worker_type,
                        title=spec.title,
                        tool_name=spec.tool_name,
                        arguments=spec.arguments,
                        assigned_worker_id=worker_id,
                        status=SubtaskStatus.PENDING.value,
                    )
                dispatched = await self._dispatch_workers_node(
                    {
                        "task_id": task_id,
                        "goal": goal,
                        "subtasks": [s.model_dump() for s in preplanned_subtasks],
                    }
                )
                await self._aggregate_results_node(
                    {
                        "task_id": task_id,
                        "goal": goal,
                        "worker_results": dispatched["worker_results"],
                    }
                )
            except EthicalBoundaryViolation as exc:
                self.store.update_task(
                    task_id,
                    status=TaskStatus.BLOCKED.value,
                    summary={"headline": exc.category, "reason": exc.reason},
                )
            return self.store.get_task(task_id)  # type: ignore[return-value]

        await self._graph.ainvoke({"task_id": task_id, "goal": goal})
        return self.store.get_task(task_id)  # type: ignore[return-value]
