"""Model Context Protocol (MCP)-compatible tool registry with HITL & ethical enforcement."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from agent_tasker.config import Settings
from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.ethics import EthicalGuardrailEngine
from agent_tasker.guardrails.hitl import HITLGatekeeper
from agent_tasker.guardrails.rate_limiter import OutboundRequestManager
from agent_tasker.schemas import ActionCategory, RiskLevel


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
    ) -> None:
        self.store = store
        self.ethics = ethics
        self.hitl = hitl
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

        # 1. Hardcoded Ethical Boundary Check
        self.ethics.validate_tool_call(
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
            pending = self.hitl.stage_mutation(
                task_id=ctx.task_id,
                subtask_id=ctx.subtask_id,
                worker_id=ctx.worker_id,
                tool_name=name,
                exact_command=exact_command,
                risk_summary=args.get("risk_summary") or tool.risk_summary,
                risk_level=tool.risk_level,
                arguments=args,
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
        if "context" in sig.parameters:
            result = tool.handler(**args, context=ctx)
        else:
            result = tool.handler(**args)
        if inspect.isawaitable(result):
            result = await result

        return {
            "status": "COMPLETED",
            "hitl_blocked": False,
            "action_category": tool.category.value,
            "result": result,
        }


def build_default_registry(
    *,
    settings: Settings,
    store: SQLiteStateStore,
    request_manager: OutboundRequestManager,
    ethics: EthicalGuardrailEngine,
    hitl: HITLGatekeeper,
) -> MCPToolRegistry:
    """Register all Pass 1 worker toolsets into an MCPToolRegistry."""
    from agent_tasker.tools.link_mapper import register_link_mapper_tools
    from agent_tasker.tools.system_inspector import register_system_inspector_tools
    from agent_tasker.tools.web_researcher import register_web_researcher_tools

    registry = MCPToolRegistry(store=store, ethics=ethics, hitl=hitl)
    register_web_researcher_tools(registry, store=store, request_manager=request_manager)
    register_link_mapper_tools(registry, store=store, request_manager=request_manager)
    register_system_inspector_tools(registry, settings=settings, store=store, hitl=hitl)
    return registry
