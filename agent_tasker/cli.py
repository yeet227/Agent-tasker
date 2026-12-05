"""Rich CLI interface for Agent-Tasker."""

from __future__ import annotations

import asyncio

import typer
import uvicorn
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from agent_tasker.agents.supervisor import SupervisorOrchestrator
from agent_tasker.config import get_settings

app = typer.Typer(help="Agent-Tasker: Local-first Windows 11 multi-agent assistant CLI.")
hitl_app = typer.Typer(help="Manage Human-in-the-Loop (HITL) pending mutations.")
app.add_typer(hitl_app, name="hitl")
console = Console()


@app.command()
def serve(
    host: str = typer.Option(None, help="Bind host (default from .env)"),
    port: int = typer.Option(None, help="Bind port (default from .env)"),
) -> None:
    """Start the local FastAPI + React Web Dashboard."""
    settings = get_settings()
    uvicorn.run(
        "agent_tasker.api:app",
        host=host or settings.host,
        port=port or settings.port,
        reload=False,
    )


@app.command()
def run(goal: str = typer.Argument(..., help="Plain-English goal for the Supervisor Agent.")) -> None:
    """Assign an open-ended task in plain English to the Supervisor Agent."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    console.print(Panel.fit(f"[bold cyan]Goal:[/] {goal}", title="Agent-Tasker Supervisor"))
    task = asyncio.run(orchestrator.run_task(goal))
    console.print(f"[bold]Task ID:[/] {task['id']} | [bold]Status:[/] {task['status']}")
    console.print(task.get("summary", {}).get("report_markdown", ""))


@app.command()
def inspect() -> None:
    """Inspect local OS health, packages (winget/apt/brew), and Windows 11 PnP drivers."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())

    async def _do():
        h = (await orchestrator.registry.call_tool("inspect_os_health"))["result"]
        p = (await orchestrator.registry.call_tool("inspect_installed_packages"))["result"]
        d = (await orchestrator.registry.call_tool("inspect_device_drivers"))["result"]
        return h, p, d

    health, packages, drivers = asyncio.run(_do())
    console.print(Panel(health["summary"], title="OS Health Telemetry", border_style="cyan"))

    pkg_table = Table(title="Package Upgrade Candidates")
    pkg_table.add_column("Package ID")
    pkg_table.add_column("Installed")
    pkg_table.add_column("Available")
    pkg_table.add_column("Suggested Command")
    for item in packages.get("packages", []):
        pkg_table.add_row(
            item["package_id"],
            item["installed_version"],
            item["available_version"],
            item["suggested_command"],
        )
    console.print(pkg_table)

    drv_table = Table(title="Device Drivers")
    drv_table.add_column("Device")
    drv_table.add_column("Version")
    drv_table.add_column("Status")
    drv_table.add_column("Suggested Command")
    for drv in drivers.get("drivers", []):
        drv_table.add_row(
            drv["device_name"],
            drv["installed_version"],
            drv["status"],
            drv.get("suggested_command", ""),
        )
    console.print(drv_table)


@hitl_app.command("list")
def hitl_list() -> None:
    """List pending and resolved HITL approval requests."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    items = orchestrator.store.list_hitl_requests()
    table = Table(title="HITL Approval Queue")
    table.add_column("ID")
    table.add_column("Status")
    table.add_column("Risk")
    table.add_column("Exact Command")
    for item in items:
        table.add_row(item["id"], item["status"], item["risk_level"], item["exact_command"])
    console.print(table)


@hitl_app.command("approve")
def hitl_approve(approval_id: str) -> None:
    """Approve and execute a queued SYSTEM_MUTATION request."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    updated = orchestrator.hitl.approve_request(approval_id)
    console.print(f"[green]Approved[/] {updated['id']}: {updated['execution_output']}")


@hitl_app.command("reject")
def hitl_reject(approval_id: str, reason: str = "Rejected via CLI") -> None:
    """Reject a queued SYSTEM_MUTATION request."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    updated = orchestrator.hitl.reject_request(approval_id, reason=reason)
    console.print(f"[yellow]Rejected[/] {updated['id']}: {updated['execution_output']}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
