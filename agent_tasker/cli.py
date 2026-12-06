"""Rich CLI interface for Agent-Tasker (Pass 2)."""

from __future__ import annotations

import asyncio

import typer
import uvicorn
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from agent_tasker.agents.supervisor import SupervisorOrchestrator
from agent_tasker.config import get_settings
from agent_tasker.watchers.inbox_watcher import InboxFolderWatcher

app = typer.Typer(help="Agent-Tasker v2: Local-first Windows 11 multi-agent assistant CLI.")
hitl_app = typer.Typer(help="Manage Human-in-the-Loop (HITL) pending mutations.")
memory_app = typer.Typer(help="Query Persistent Vector Knowledge Graph and playbooks.")
restore_app = typer.Typer(help="Inspect and execute Pre-Flight Restore Point rollbacks.")
inbox_app = typer.Typer(help="Scan and organize watched inbox/ folder.")
app.add_typer(hitl_app, name="hitl")
app.add_typer(memory_app, name="memory")
app.add_typer(restore_app, name="restore")
app.add_typer(inbox_app, name="inbox")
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
    console.print(Panel.fit(f"[bold cyan]Goal:[/] {goal}", title="Agent-Tasker v2 Supervisor"))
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
    table.add_column("Sig Verified")
    table.add_column("Exact Command")
    for item in items:
        table.add_row(
            item["id"],
            item["status"],
            str(item.get("signature_verified", False)),
            item["exact_command"],
        )
    console.print(table)


@hitl_app.command("approve")
def hitl_approve(approval_id: str) -> None:
    """Create Pre-Flight Restore Point and execute a queued SYSTEM_MUTATION request."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    updated = orchestrator.hitl.approve_request(approval_id)
    console.print(f"[green]Approved[/] {updated['id']}: {updated['execution_output']}")


@hitl_app.command("reject")
def hitl_reject(approval_id: str, reason: str = "Rejected via CLI") -> None:
    """Reject a queued SYSTEM_MUTATION request."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    updated = orchestrator.hitl.reject_request(approval_id, reason=reason)
    console.print(f"[yellow]Rejected[/] {updated['id']}: {updated['execution_output']}")


@memory_app.command("search")
def memory_search(query: str) -> None:
    """Semantically search the persistent Vector Knowledge Graph."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    hits = orchestrator.knowledge_graph.semantic_search(query, top_k=5)
    for hit in hits:
        console.print(f"[cyan]{hit['score']:.3f}[/] {hit['title']} — {hit['source_url']}")


@restore_app.command("list")
def restore_list() -> None:
    """List created pre-flight restore points."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    for rp in orchestrator.store.list_restore_points():
        console.print(f"{rp['id']} | {rp['status']} | {rp['rollback_command']}")


@restore_app.command("rollback")
def restore_rollback(restore_id: str) -> None:
    """Trigger one-click rollback for a pre-flight restore point."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    res = orchestrator.restore_manager.execute_rollback(restore_id)
    console.print(f"[yellow]Rolled Back[/] {res['id']}: {res['rollback_output']}")


@inbox_app.command("scan")
def inbox_scan() -> None:
    """Scan watched inbox/ directory and process dropped PDFs & logs."""
    cfg = get_settings()
    orchestrator = SupervisorOrchestrator(settings=cfg)
    watcher = InboxFolderWatcher(
        inbox_dir=cfg.watched_inbox_dir,
        store=orchestrator.store,
        knowledge_graph=orchestrator.knowledge_graph,
        vault_exporter=orchestrator.vault_exporter,
    )
    items = watcher.scan_and_process_once()
    console.print(f"Processed {len(items)} inbox file(s).")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
