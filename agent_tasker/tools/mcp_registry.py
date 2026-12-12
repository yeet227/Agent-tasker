"""Model Context Protocol (MCP)-compatible tool registry with HITL, Secret Proxy, Verifier, and Ethical enforcement."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any

from agent_tasker.config import Settings
from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.ethics import EthicalGuardrailEngine
from agent_tasker.guardrails.governor import SecretCredentialProxy
from agent_tasker.guardrails.hitl import HITLGatekeeper
from agent_tasker.guardrails.rate_limiter import OutboundRequestManager
from agent_tasker.schemas import ActionCategory, RiskLevel

if TYPE_CHECKING:
    from agent_tasker.agents.verifier import VerifierCriticAgent


@dataclass
class ToolExecutionContext:
    task_id: str = "standalone"
    subtask_id: str | None = None
    worker_id: str = "mcp-client"


@dataclass
class MCPToolDefinition:
    name: str
    description: str
    input_schema: dict[str, Any]
    category: ActionCategory
    risk_summary: str
    risk_level: RiskLevel = RiskLevel.LOW
    handler: Callable[..., Any] | None = None
    command_builder: Callable[[dict[str, Any]], str] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_mcp_schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {
                "actionCategory": self.category.value,
                "riskLevel": self.risk_level.value,
                "riskSummary": self.risk_summary,
                "requiresHumanApproval": self.category == ActionCategory.SYSTEM_MUTATION,
            },
        }


class MCPToolRegistry:
    """MCP-compatible tool discovery and guarded invocation engine."""

    def __init__(
        self,
        *,
        store: SQLiteStateStore,
        ethics: EthicalGuardrailEngine,
        hitl: HITLGatekeeper,
        credential_proxy: SecretCredentialProxy | None = None,
        verifier: "VerifierCriticAgent | None" = None,
    ) -> None:
        if verifier is None:
            from agent_tasker.agents.verifier import VerifierCriticAgent

            verifier = VerifierCriticAgent(store=store)
        self.store = store
        self.ethics = ethics
        self.hitl = hitl
        self.credential_proxy = credential_proxy or SecretCredentialProxy(store=store)
        self.verifier = verifier
        self._tools: dict[str, MCPToolDefinition] = {}

    def register_tool(self, tool: MCPToolDefinition) -> None:
        self._tools[tool.name] = tool

    def get_tool(self, name: str) -> MCPToolDefinition:
        if name not in self._tools:
            raise KeyError(f"Unknown MCP tool '{name}'")
        return self._tools[name]

    def list_tools(self) -> list[dict[str, Any]]:
        return [tool.to_mcp_schema() for tool in self._tools.values()]

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        context: ToolExecutionContext | None = None,
    ) -> dict[str, Any]:
        args = arguments or {}
        ctx = context or ToolExecutionContext()
        tool = self.get_tool(name)

        # 1. Hardcoded Ethical Boundary Check & Secret/Cookie Isolation Proxy
        self.ethics.validate_tool_call(
            name,
            args,
            task_id=ctx.task_id,
            worker_id=ctx.worker_id,
        )
        self.credential_proxy.validate_arguments(
            name,
            args,
            task_id=ctx.task_id,
            worker_id=ctx.worker_id,
        )

        # 2. Human-in-the-Loop (HITL) Gate for SYSTEM_MUTATION tools
        if tool.category == ActionCategory.SYSTEM_MUTATION:
            exact_command = (
                tool.command_builder(args)
                if tool.command_builder is not None
                else f"{name} {args}"
            )
            sha256_checksum: str | None = args.get("expected_sha256") or args.get("sha256")
            publisher_sig: str | None = args.get("publisher")
            sig_verified = False
            effective_risk_level = tool.risk_level
            effective_risk_summary = str(args.get("risk_summary") or tool.risk_summary)
            if name in {"stage_package_update", "stage_driver_update"}:
                artifact = str(
                    args.get("package_id") or args.get("device_name") or exact_command
                )
                art_lower = artifact.lower()
                if "microsoft" in art_lower or "powertoys" in art_lower or "windowsterminal" in art_lower:
                    default_pub: str | None = "CN=Microsoft Corporation"
                elif "intel" in art_lower:
                    default_pub = "CN=Intel Corporation"
                elif "realtek" in art_lower:
                    default_pub = "CN=Realtek Semiconductor Corp."
                elif "nvidia" in art_lower:
                    default_pub = "CN=NVIDIA Corporation"
                elif "git" in art_lower:
                    default_pub = "CN=GitForWindows"
                else:
                    default_pub = None

                v_report = self.verifier.verify_software_update(
                    target_id=ctx.task_id,
                    artifact_name=artifact,
                    expected_sha256=sha256_checksum,
                    publisher=publisher_sig or default_pub,
                    task_id=ctx.task_id,
                )
                sha256_checksum = v_report.sha256_actual
                publisher_sig = v_report.publisher_signature
                sig_verified = v_report.signature_verified
                if v_report.status in {"CHECKSUM_MISMATCH", "SIGNATURE_INVALID", "FLAGGED"}:
                    effective_risk_level = RiskLevel.HIGH
                    effective_risk_summary = (
                        f"[VERIFIER {v_report.status}] {v_report.summary} | {effective_risk_summary}"
                    )

            pending = self.hitl.stage_mutation(
                task_id=ctx.task_id,
                subtask_id=ctx.subtask_id,
                worker_id=ctx.worker_id,
                tool_name=name,
                exact_command=exact_command,
                risk_summary=effective_risk_summary,
                risk_level=effective_risk_level,
                arguments=args,
                sha256_checksum=sha256_checksum,
                publisher_signature=publisher_sig,
                signature_verified=sig_verified,
            )
            return {
                "status": "PENDING_APPROVAL",
                "hitl_blocked": True,
                "action_category": tool.category.value,
                "approval": {
                    "approval_id": pending.approval_id,
                    "status": pending.status,
                    "tool_name": pending.tool_name,
                    "exact_command": pending.exact_command,
                    "risk_level": pending.risk_level,
                    "risk_summary": pending.risk_summary,
                    "sha256_checksum": pending.sha256_checksum,
                    "publisher_signature": pending.publisher_signature,
                    "signature_verified": pending.signature_verified,
                    "message": pending.message,
                },
            }

        # 3. READ_ONLY autonomous execution
        if tool.handler is None:
            raise RuntimeError(f"READ_ONLY tool '{name}' has no registered handler")

        self.store.add_log(
            level="INFO",
            event_type="MCP_TOOL_CALL",
            message=f"Executing READ_ONLY MCP tool '{name}'",
            task_id=ctx.task_id,
            subtask_id=ctx.subtask_id,
            worker_id=ctx.worker_id,
            metadata={"tool_name": name, "category": tool.category.value},
        )
        sig = inspect.signature(tool.handler)
        accepts_kwargs = any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
        call_kwargs = (
            dict(args)
            if accepts_kwargs
            else {k: v for k, v in args.items() if k in sig.parameters and k != "context"}
        )
        if inspect.iscoroutinefunction(tool.handler):
            if "context" in sig.parameters:
                result = await tool.handler(**call_kwargs, context=ctx)
            else:
                result = await tool.handler(**call_kwargs)
        else:
            if "context" in sig.parameters:
                call_kwargs["context"] = ctx
            result = await asyncio.to_thread(partial(tool.handler, **call_kwargs))
            if inspect.isawaitable(result):
                result = await result

        sanitized = self.credential_proxy.sanitize_payload(result)
        return {
            "status": "COMPLETED",
            "hitl_blocked": False,
            "action_category": tool.category.value,
            "result": sanitized,
        }


def build_default_registry(
    *,
    settings: Settings,
    store: SQLiteStateStore,
    request_manager: OutboundRequestManager,
    ethics: EthicalGuardrailEngine,
    hitl: HITLGatekeeper,
    credential_proxy: SecretCredentialProxy | None = None,
    verifier: "VerifierCriticAgent | None" = None,
) -> MCPToolRegistry:
    """Register all Pass 1 + Pass 2 worker toolsets into an MCPToolRegistry."""
    from agent_tasker.agents.verifier import VerifierCriticAgent, register_verifier_tools
    from agent_tasker.tools.link_mapper import register_link_mapper_tools
    from agent_tasker.tools.playwright_worker import register_playwright_tools
    from agent_tasker.tools.system_inspector import register_system_inspector_tools
    from agent_tasker.tools.web_researcher import register_web_researcher_tools

    proxy = credential_proxy or SecretCredentialProxy(store=store)
    ver = verifier or VerifierCriticAgent(store=store)
    registry = MCPToolRegistry(
        store=store,
        ethics=ethics,
        hitl=hitl,
        credential_proxy=proxy,
        verifier=ver,
    )
    register_web_researcher_tools(registry, store=store, request_manager=request_manager)
    register_playwright_tools(
        registry, store=store, request_manager=request_manager, credential_proxy=proxy
    )
    register_link_mapper_tools(registry, store=store, request_manager=request_manager)
    register_system_inspector_tools(registry, settings=settings, store=store, hitl=hitl)
    register_verifier_tools(registry, store=store)
    return registry
