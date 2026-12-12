"""LangGraph Supervisor-Worker Swarm engine with 4-strategy discovery, Verifier, Governor, Knowledge Graph, and Vault export."""

from __future__ import annotations

import asyncio
import hashlib
import re
from typing import Any, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph

from agent_tasker.agents.llm_client import LLMClient
from agent_tasker.agents.verifier import VerifierCriticAgent
from agent_tasker.config import Settings
from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.ethics import EthicalBoundaryViolation, EthicalGuardrailEngine
from agent_tasker.guardrails.governor import (
    CredentialAccessViolation,
    ResourceLimitExceededError,
    SecretCredentialProxy,
    SwarmResourceGovernor,
)
from agent_tasker.guardrails.hitl import HITLGatekeeper
from agent_tasker.guardrails.rate_limiter import OutboundRequestManager
from agent_tasker.guardrails.restore_point import RestorePointManager
from agent_tasker.memory.knowledge_graph import LocalVectorKnowledgeGraph
from agent_tasker.memory.playbooks import PlaybookMemoryStore
from agent_tasker.memory.vault_exporter import MarkdownVaultExporter
from agent_tasker.models.manager import LocalModelManager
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


def _extract_urls(text: str) -> list[str]:
    raw = _URL_RE.findall(text or "")
    cleaned: list[str] = []
    for candidate in raw:
        stripped = candidate.rstrip(".,;:!?)]}>\"'")
        if stripped:
            cleaned.append(stripped)
    return cleaned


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
    LangGraph-backed Supervisor Agent coordinating multi-strategy Parallel Discovery Swarms,
    Playwright dynamic rendering, Verifier/Critic audits, Persistent Vector Knowledge Graph,
    Episodic Playbooks, Markdown Vault export, and Resource/Secret Governance.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        store: SQLiteStateStore | None = None,
        request_manager: OutboundRequestManager | None = None,
        governor: SwarmResourceGovernor | None = None,
    ) -> None:
        self.settings = settings or Settings()
        self.settings.ensure_runtime_dirs()
        self.store = store or SQLiteStateStore(self.settings.ensure_db_dir())
        self.ethics = EthicalGuardrailEngine(store=self.store)
        self.credential_proxy = SecretCredentialProxy(store=self.store)
        self.governor = governor or SwarmResourceGovernor(
            settings=self.settings, store=self.store
        )
        self.verifier = VerifierCriticAgent(store=self.store)
        self.knowledge_graph = LocalVectorKnowledgeGraph(
            store=self.store, index_dir=self.settings.vector_index_dir
        )
        self.playbooks = PlaybookMemoryStore(
            store=self.store, playbooks_dir=self.settings.playbooks_dir
        )
        self.vault_exporter = MarkdownVaultExporter(vault_dir=self.settings.vault_export_dir)
        self.request_manager = request_manager or OutboundRequestManager(
            rate_limit_seconds=self.settings.per_domain_rate_limit_seconds,
            user_agent=self.settings.user_agent,
            strict_robots_txt=self.settings.strict_robots_txt,
            max_backoff_retries=self.settings.max_backoff_retries,
            backoff_base_seconds=self.settings.backoff_base_seconds,
            timeout_seconds=self.settings.http_timeout_seconds,
            store=self.store,
        )
        self.restore_manager = RestorePointManager(
            store=self.store,
            os_profile=self.settings.target_os_profile,
            execution_mode=self.settings.hitl_execution_mode,
        )
        self.hitl = HITLGatekeeper(
            store=self.store,
            execution_mode=self.settings.hitl_execution_mode,
            require_preflight_restore_point=self.settings.require_preflight_restore_point,
            os_profile=self.settings.target_os_profile,
            restore_manager=self.restore_manager,
        )
        self.registry: MCPToolRegistry = build_default_registry(
            settings=self.settings,
            store=self.store,
            request_manager=self.request_manager,
            ethics=self.ethics,
            hitl=self.hitl,
            credential_proxy=self.credential_proxy,
            verifier=self.verifier,
        )
        self.llm = LLMClient(self.settings)
        self.model_manager = LocalModelManager(settings=self.settings, store=self.store)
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
            self.credential_proxy.validate_arguments(
                "supervisor_goal", {"goal": goal}, task_id=task_id, worker_id="supervisor"
            )
            self.governor.check_and_reserve_tokens(
                task_id=task_id, requested_tokens=300, worker_id="supervisor"
            )
            self.store.update_task(task_id, status=TaskStatus.RUNNING.value)
            self.store.add_log(
                level="INFO",
                event_type="SUPERVISOR_ETHICS_PASS",
                message="Goal cleared ethical, credential proxy, and resource governor gates.",
                task_id=task_id,
                worker_id="supervisor",
            )
            return {"blocked": False}
        except (
            EthicalBoundaryViolation,
            CredentialAccessViolation,
            ResourceLimitExceededError,
        ) as exc:
            summary = {
                "headline": f"Blocked [{type(exc).__name__}]",
                "reason": str(exc),
                "report_markdown": f"## Task Blocked\n\n{exc}",
            }
            self.store.update_task(task_id, status=TaskStatus.BLOCKED.value, summary=summary)
            return {"blocked": True, "block_reason": str(exc), "final_summary": summary}

    def _heuristic_decompose(
        self, task_id: str, goal: str, matched_playbooks: list[dict[str, Any]]
    ) -> list[SubtaskSpecSchema]:
        lowered = goal.lower()
        urls = _extract_urls(goal)
        specs: list[SubtaskSpecSchema] = []

        playbook_fallbacks: list[str] = []
        for pb in matched_playbooks:
            for step in pb.get("workaround_steps", []):
                playbook_fallbacks.extend(_extract_urls(step))

        wants_system = any(
            kw in lowered
            for kw in (
                "system", "driver", "winget", "choco", "package", "os", "windows",
                "health", "update", "upgrade", "audit", "fwupdmgr", "apt",
            )
        )
        wants_map = any(
            kw in lowered for kw in ("map", "crawl", "graph", "link", "topology", "relationship")
        )
        wants_dynamic = any(
            kw in lowered for kw in ("playwright", "javascript", "dynamic", "render", "spa", "browser")
        )
        wants_research = any(
            kw in lowered
            for kw in (
                "research", "search", "find", "report", "read", "pdf", "doc",
                "summary", "explain", "swarm", "discover", "compare",
            )
        )
        wants_mutation = any(
            kw in lowered
            for kw in ("update", "upgrade", "install", "apply", "patch", "fix", "stage", "write")
        )

        # 1. Explicit URLs spread laterally (Playwright if dynamic/JS, WebResearcher + LinkMapper)
        for idx, url in enumerate(urls):
            if wants_dynamic:
                specs.append(
                    SubtaskSpecSchema(
                        task_id=task_id,
                        worker_type="playwright_browser",
                        title=f"Playwright render: {url}",
                        tool_name="render_dynamic_page",
                        arguments={"url": url, "extract_links": True},
                        strategy="playwright_dynamic",
                    )
                )
            else:
                specs.append(
                    SubtaskSpecSchema(
                        task_id=task_id,
                        worker_type="web_researcher",
                        title=f"Extract & analyze: {url}",
                        tool_name="search_and_extract_web",
                        arguments={"query": goal, "url": url, "strategy": "official_docs"},
                        fallback_targets=playbook_fallbacks,
                        strategy="official_docs",
                    )
                )
            if wants_map or (len(urls) == 1 and "link" in lowered):
                specs.append(
                    SubtaskSpecSchema(
                        task_id=task_id,
                        worker_type="link_mapper",
                        title=f"Map domain links: {url}",
                        tool_name="map_domain_links",
                        arguments={"url": url, "max_pages": 3},
                    )
                )

        # 2. Multi-Strategy 4-Worker Parallel Discovery Swarm for complex research queries
        if not urls and wants_research:
            strategies = [
                ("official_docs", "Worker A — Official Docs & APIs"),
                ("github_repos", "Worker B — GitHub & Open Repositories"),
                ("web_archives", "Worker C — Wayback Machine Archives"),
                ("search_operators", "Worker D — Targeted Search Operators"),
            ]
            for strat_key, strat_label in strategies:
                specs.append(
                    SubtaskSpecSchema(
                        task_id=task_id,
                        worker_type="web_researcher",
                        title=f"{strat_label}: {goal[:44]}",
                        tool_name="search_and_extract_web",
                        arguments={"query": goal, "strategy": strat_key},
                        fallback_targets=playbook_fallbacks,
                        strategy=strat_key,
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
            specs.extend(
                [
                    SubtaskSpecSchema(
                        task_id=task_id,
                        worker_type="system_inspector",
                        title="Inspect Windows 10/11 OS health & telemetry",
                        tool_name="inspect_os_health",
                        arguments={},
                    ),
                    SubtaskSpecSchema(
                        task_id=task_id,
                        worker_type="system_inspector",
                        title="Audit installed packages (winget/choco/native)",
                        tool_name="inspect_installed_packages",
                        arguments={},
                    ),
                    SubtaskSpecSchema(
                        task_id=task_id,
                        worker_type="system_inspector",
                        title="Audit signed PnP device drivers (pnputil)",
                        tool_name="inspect_device_drivers",
                        arguments={},
                    ),
                ]
            )

        # 5. Stage HITL-gated mutations if requested
        if wants_mutation and wants_system:
            if "driver" in lowered:
                specs.append(
                    SubtaskSpecSchema(
                        task_id=task_id,
                        worker_type="system_inspector",
                        title="Stage Intel Wi-Fi 6E driver update (HITL + Checksum gated)",
                        tool_name="stage_driver_update",
                        arguments={
                            "device_name": "Intel(R) Wi-Fi 6E AX211 160MHz",
                            "inf_path": r"C:\Drivers\IntelWiFi\Netwtw6e.inf",
                            "publisher": "CN=Intel Corporation",
                        },
                    )
                )
            if any(k in lowered for k in ("package", "winget", "choco", "upgrade", "update", "software")):
                specs.append(
                    SubtaskSpecSchema(
                        task_id=task_id,
                        worker_type="system_inspector",
                        title="Stage Microsoft.PowerToys package upgrade (HITL + Checksum gated)",
                        tool_name="stage_package_update",
                        arguments={
                            "package_id": "Microsoft.PowerToys",
                            "version": "0.86.0",
                            "publisher": "CN=Microsoft Corporation",
                        },
                    )
                )

        if not specs:
            specs = [
                SubtaskSpecSchema(
                    task_id=task_id,
                    worker_type="web_researcher",
                    title=f"Worker A — Official Docs: {goal[:44]}",
                    tool_name="search_and_extract_web",
                    arguments={"query": goal, "strategy": "official_docs"},
                    strategy="official_docs",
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
        matched_playbooks = self.playbooks.find_matching_playbooks(goal)
        if matched_playbooks:
            self.store.add_log(
                level="INFO",
                event_type="PLAYBOOK_RECALLED",
                message=f"Recalled {len(matched_playbooks)} episodic playbook(s) matching goal.",
                task_id=task_id,
                worker_id="supervisor",
                metadata={"slugs": [p["slug"] for p in matched_playbooks]},
            )

        llm_plan = await self.llm.complete_json(
            system_prompt=(
                "You are the SupervisorAgent of Agent-Tasker. Decompose the user goal into independent "
                "parallel subtasks JSON: {\"subtasks\": [{\"worker_type\": \"web_researcher|playwright_browser|"
                "link_mapper|system_inspector\", \"title\": \"...\", \"tool_name\": \"search_and_extract_web|"
                "render_dynamic_page|map_domain_links|inspect_os_health|inspect_installed_packages|"
                "inspect_device_drivers|stage_package_update|stage_driver_update\", \"strategy\": \"official_docs|"
                "github_repos|web_archives|search_operators\", \"arguments\": {}}]}. Only choose registered tool names."
            ),
            user_prompt=goal,
        )

        specs: list[SubtaskSpecSchema] = []
        valid_tools = {t["name"] for t in self.registry.list_tools()}
        if llm_plan and isinstance(llm_plan.get("subtasks"), list):
            for raw in llm_plan["subtasks"][:8]:
                if not isinstance(raw, dict):
                    continue
                t_name = raw.get("tool_name")
                w_type = raw.get("worker_type")
                raw_args = raw.get("arguments")
                safe_args = dict(raw_args) if isinstance(raw_args, dict) else {}
                if t_name in valid_tools and w_type in {
                    "web_researcher",
                    "playwright_browser",
                    "link_mapper",
                    "system_inspector",
                }:
                    specs.append(
                        SubtaskSpecSchema(
                            task_id=task_id,
                            worker_type=w_type,
                            title=str(raw.get("title") or t_name),
                            tool_name=t_name,
                            arguments=safe_args,
                            strategy=raw.get("strategy") if isinstance(raw.get("strategy"), str) else None,
                        )
                    )

        if not specs:
            specs = self._heuristic_decompose(task_id, goal, matched_playbooks)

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
            message=(
                f"Supervisor spawned {len(specs)} subtask(s) "
                f"(cap={self.settings.max_concurrent_workers}, matched_playbooks={len(matched_playbooks)})"
            ),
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
                try:
                    self.governor.check_and_reserve_tokens(
                        task_id=task_id, requested_tokens=600, worker_id=worker_id
                    )
                except ResourceLimitExceededError as exc:
                    err_res = WorkerResultSchema(
                        subtask_id=spec.subtask_id,
                        worker_id=worker_id,
                        worker_type=spec.worker_type,
                        title=spec.title,
                        status=SubtaskStatus.FAILED,
                        strategy=spec.strategy,
                        output={"error": str(exc), "summary": f"Throttled by ResourceGovernor: {exc}"},
                    )
                    self.store.update_subtask(
                        spec.subtask_id,
                        status=SubtaskStatus.FAILED.value,
                        result=err_res.model_dump(),
                        completed=True,
                    )
                    return err_res.model_dump()

                self.store.update_subtask(spec.subtask_id, status=SubtaskStatus.RUNNING.value)
                self.store.add_log(
                    level="INFO",
                    event_type="WORKER_STARTED",
                    message=f"{worker_id} started subtask: {spec.title}",
                    task_id=task_id,
                    subtask_id=spec.subtask_id,
                    worker_id=worker_id,
                    metadata={"strategy": spec.strategy},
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
                            strategy=spec.strategy,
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
                        strategy=spec.strategy or tool_result.get("strategy"),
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
                        metadata={"fallback_used": res.fallback_used, "strategy": res.strategy},
                    )
                    return res.model_dump()

                except Exception as exc:
                    err_res = WorkerResultSchema(
                        subtask_id=spec.subtask_id,
                        worker_id=worker_id,
                        worker_type=spec.worker_type,
                        title=spec.title,
                        status=SubtaskStatus.FAILED,
                        strategy=spec.strategy,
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

    @staticmethod
    def _deduplicate_sections(results: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
        """Merge and deduplicate swarm findings across strategies by URL & content fingerprint."""
        seen_keys: set[str] = set()
        merged_sections: list[dict[str, Any]] = []
        merged_sources: list[str] = []

        for r in results:
            out = r.get("output", {})
            strategy = r.get("strategy") or out.get("strategy") or r.get("worker_type")
            for sec in out.get("sections", []):
                url = str(sec.get("url", ""))
                excerpt = str(sec.get("excerpt", ""))
                fp = hashlib.sha256(f"{url}|{excerpt[:160]}".encode("utf-8")).hexdigest()[:16]
                if fp in seen_keys:
                    continue
                seen_keys.add(fp)
                enriched = dict(sec)
                enriched["strategy"] = strategy
                enriched["confidence"] = 0.72 if sec.get("doc_type") == "CACHED_DOC" else 0.95
                merged_sections.append(enriched)
            for src in out.get("sources", []):
                if src not in merged_sources:
                    merged_sources.append(src)

        merged_sections.sort(key=lambda s: float(s.get("confidence", 0.5)), reverse=True)
        return merged_sections, merged_sources

    async def _aggregate_results_node(self, state: SupervisorState) -> SupervisorState:
        task_id = state["task_id"]
        goal = state["goal"]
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

        merged_sections, all_sources = self._deduplicate_sections(results)
        clean_sections = self.credential_proxy.sanitize_payload(merged_sections)
        clean_sources = [self.credential_proxy.redact_secrets(str(s)) for s in all_sources]

        strategies_used = sorted(
            {
                str(r.get("strategy"))
                for r in results
                if r.get("strategy")
            }
        )

        report_sections = [f"## Task Synthesis: {goal}"]
        if strategies_used:
            report_sections.append(
                f"**Swarm Discovery Strategies:** {', '.join(f'`{s}`' for s in strategies_used)} "
                f"({len(clean_sections)} deduplicated source section(s))"
            )

        hitl_ids: list[str] = []
        fallback_count = 0
        saved_playbooks: list[dict[str, Any]] = []

        for r in results:
            out = r.get("output", {})
            if r.get("fallback_used"):
                fallback_count += 1
                for ev in r.get("fallback_history", []):
                    if ev.get("outcome") == "RECOVERED":
                        pb = self.playbooks.save_playbook(
                            title=f"Recover from {ev['obstacle']} ({r['worker_type']})",
                            trigger_pattern=ev["primary_target"],
                            obstacle_type=ev["obstacle"],
                            workaround_steps=[
                                f"Detect obstacle `{ev['obstacle']}` on `{ev['primary_target']}`",
                                f"Pivot via `{ev['alternative_target']}` using rate-limited OutboundRequestManager",
                            ],
                            task_id=task_id,
                        )
                        saved_playbooks.append(pb)

            if out.get("graph", {}).get("edges"):
                self.knowledge_graph.add_link_relationships(
                    edges=out["graph"]["edges"], task_id=task_id
                )

            hitl_ids.extend(r.get("hitl_request_ids", []))
            report_sections.append(f"### [{r['worker_type']}] {r['title']} ({r['status']})")
            report_sections.append(str(out.get("summary") or "Completed."))

        # Persist extracted documents into Local Vector Knowledge Graph
        kg_indexed = 0
        for sec in clean_sections:
            self.knowledge_graph.add_document(
                title=str(sec.get("title", "Untitled")),
                content=str(sec.get("excerpt", "")),
                source_url=str(sec.get("url", "")),
                doc_type=str(sec.get("doc_type", "HTML")),
                strategy=str(sec.get("strategy", "general")),
                task_id=task_id,
            )
            kg_indexed += 1

        # Run Verifier / Critic audit on research claims when sources exist
        verification_report: dict[str, Any] | None = None
        if clean_sections:
            claims_blob = "\n".join(str(sec.get("excerpt", "")) for sec in clean_sections)
            ver = self.verifier.verify_research_claims(
                target_id=task_id,
                claims_text=claims_blob,
                sources_data=clean_sections,
                task_id=task_id,
            )
            verification_report = ver.model_dump()
            report_sections.append(f"### [verifier_agent] Pre-Delivery Audit ({ver.status})\n{ver.summary}")

        ai_synthesis: str | None = None
        ai_model_used: str | None = None
        if self.settings.llm_provider != "heuristic" and results:
            worker_context_parts: list[str] = []
            for r in results[:6]:
                out = r.get("output", {})
                snippet = str(out.get("summary") or "")[:650]
                if snippet:
                    worker_context_parts.append(
                        f"- [{r['worker_type']}] {r['title']}: {snippet}"
                    )
            worker_context = self.credential_proxy.redact_secrets("\n".join(worker_context_parts))
            if worker_context.strip():
                chat_res = await self.llm.chat(
                    [
                        {
                            "role": "user",
                            "content": (
                                f"User goal: {goal}\n\n"
                                f"Collected worker findings:\n{worker_context}\n\n"
                                "Provide a concise, helpful plain-English executive summary "
                                "directly addressing the user's goal based only on these findings."
                            ),
                        }
                    ],
                    system_prompt=(
                        "You are the Agent-Tasker Supervisor Assistant. Summarize verified findings "
                        "clearly, accurately, and concisely for the user on Windows 10/11."
                    ),
                )
                if chat_res.get("ok") and chat_res.get("content"):
                    ai_synthesis = self.credential_proxy.redact_secrets(str(chat_res["content"]))
                    ai_model_used = str(chat_res.get("model") or self.settings.ollama_model)
                    insert_idx = 2 if len(report_sections) > 1 and strategies_used else 1
                    report_sections.insert(
                        insert_idx,
                        f"### [local_ai] Executive Summary ({ai_model_used})\n{ai_synthesis}",
                    )

        report_markdown = self.credential_proxy.redact_secrets("\n\n".join(report_sections))
        summary: dict[str, Any] = {
            "worker_count": len(results),
            "strategies_used": strategies_used,
            "deduplicated_sections": len(clean_sections),
            "kg_indexed_count": kg_indexed,
            "fallback_recoveries": fallback_count,
            "playbooks_saved": len(saved_playbooks),
            "pending_hitl_approvals": len(hitl_ids),
            "hitl_request_ids": hitl_ids,
            "sources": clean_sources,
            "verification": verification_report,
            "ai_synthesis": ai_synthesis,
            "ai_model_used": ai_model_used,
            "tokens_used": self.governor.get_task_tokens(task_id),
            "report_markdown": report_markdown,
        }
        self.store.update_task(task_id, status=final_status, summary=summary)

        # Auto-export Obsidian / VS Code Markdown Vault note without letting disk hiccups break task state
        task_record = self.store.get_task(task_id)
        if task_record:
            try:
                vault_export = self.vault_exporter.export_task_to_vault(
                    task_record,
                    verification_report=verification_report,
                    playbooks=saved_playbooks,
                )
                summary["vault_export"] = vault_export
                self.store.update_task(task_id, status=final_status, summary=summary)
            except Exception as exc:
                self.store.add_log(
                    level="WARNING",
                    event_type="VAULT_EXPORT_WARNING",
                    message=f"Markdown vault export warning for task '{task_id}': {exc}",
                    task_id=task_id,
                    worker_id="vault-exporter",
                )

        self.store.add_log(
            level="INFO",
            event_type="SUPERVISOR_AGGREGATED",
            message=(
                f"Supervisor aggregated {len(results)} worker(s); KG indexed={kg_indexed}; "
                f"status={final_status}"
            ),
            task_id=task_id,
            worker_id="supervisor",
            metadata={"status": final_status, "hitl_pending": len(hitl_ids), "kg_indexed": kg_indexed},
        )
        return {"final_summary": summary}

    async def run_task(
        self,
        goal: str,
        *,
        preplanned_subtasks: list[SubtaskSpecSchema] | None = None,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        """Run a goal end-to-end through the LangGraph Supervisor-Worker state machine."""
        task_id = task_id or str(uuid4())
        self.store.create_task(
            task_id=task_id,
            goal=goal,
            status=TaskStatus.PENDING.value,
            max_concurrency=self.settings.max_concurrent_workers,
        )

        if preplanned_subtasks is not None:
            try:
                self.ethics.validate_text(goal, task_id=task_id, worker_id="supervisor")
                self.credential_proxy.validate_arguments(
                    "supervisor_goal", {"goal": goal}, task_id=task_id, worker_id="supervisor"
                )
                self.governor.check_and_reserve_tokens(
                    task_id=task_id, requested_tokens=300, worker_id="supervisor"
                )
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
            except (
                EthicalBoundaryViolation,
                CredentialAccessViolation,
                ResourceLimitExceededError,
            ) as exc:
                self.store.update_task(
                    task_id,
                    status=TaskStatus.BLOCKED.value,
                    summary={
                        "headline": type(exc).__name__,
                        "reason": str(exc),
                        "report_markdown": f"## Task Blocked\n\n{exc}",
                    },
                )
            except Exception as exc:
                self.store.add_log(
                    level="ERROR",
                    event_type="SUPERVISOR_TASK_FAILED",
                    message=f"Unexpected task failure: {exc}",
                    task_id=task_id,
                    worker_id="supervisor",
                )
                self.store.update_task(
                    task_id,
                    status=TaskStatus.FAILED.value,
                    summary={
                        "headline": f"Failed [{type(exc).__name__}]",
                        "reason": str(exc),
                        "report_markdown": f"## Task Failed\n\n{exc}",
                    },
                )
            return self.store.get_task(task_id)  # type: ignore[return-value]

        try:
            await self._graph.ainvoke({"task_id": task_id, "goal": goal})
        except Exception as exc:
            self.store.add_log(
                level="ERROR",
                event_type="SUPERVISOR_TASK_FAILED",
                message=f"Unexpected LangGraph execution failure: {exc}",
                task_id=task_id,
                worker_id="supervisor",
            )
            self.store.update_task(
                task_id,
                status=TaskStatus.FAILED.value,
                summary={
                    "headline": f"Failed [{type(exc).__name__}]",
                    "reason": str(exc),
                    "report_markdown": f"## Task Failed\n\n{exc}",
                },
            )
        return self.store.get_task(task_id)  # type: ignore[return-value]
