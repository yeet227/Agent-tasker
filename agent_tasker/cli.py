"""Rich CLI interface for Agent-Tasker (Pass 2)."""

from __future__ import annotations

import asyncio
from pathlib import Path
import socket
import sys
import threading
import time
import webbrowser

import httpx
import typer
import uvicorn
from rich.console import Console
from rich.panel import Panel
from rich.table import Table


def _configure_utf8_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


_configure_utf8_streams()

from agent_tasker.agents.supervisor import SupervisorOrchestrator
from agent_tasker.config import get_settings
from agent_tasker.watchers.inbox_watcher import InboxFolderWatcher

app = typer.Typer(help="Agent-Tasker v2.1: Local-first Windows 10/11 multi-agent assistant CLI.")
hitl_app = typer.Typer(help="Manage Human-in-the-Loop (HITL) pending mutations.")
memory_app = typer.Typer(help="Query Persistent Vector Knowledge Graph and playbooks.")
restore_app = typer.Typer(help="Inspect and execute Pre-Flight Restore Point rollbacks.")
inbox_app = typer.Typer(help="Scan and organize watched inbox/ folder.")
models_app = typer.Typer(help="Detect hardware & auto-install multi-size local Ollama AI models.")
app.add_typer(hitl_app, name="hitl")
app.add_typer(memory_app, name="memory")
app.add_typer(restore_app, name="restore")
app.add_typer(inbox_app, name="inbox")
app.add_typer(models_app, name="models")
console = Console()


def _is_port_free(host: str, port: int) -> bool:
    clean_host = (host or "127.0.0.1").strip().strip("[]") or "127.0.0.1"
    family = socket.AF_INET6 if ":" in clean_host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((clean_host, int(port)))
            return True
        except OSError:
            return False


def _resolve_bind_and_browser_url(
    bind_host: str,
    requested_port: int,
    *,
    auto_port: bool = True,
) -> tuple[str, int, str, bool]:
    """Resolve safe bind host, an available port, and a browser-clickable localhost IP URL."""
    clean_bind = (bind_host or "127.0.0.1").strip() or "127.0.0.1"
    browser_host = "127.0.0.1" if clean_bind in {"0.0.0.0", "::", "[::]", ""} else clean_bind

    if _is_port_free(clean_bind, requested_port):
        return clean_bind, requested_port, browser_host, False

    if not auto_port:
        raise RuntimeError(
            f"Port {requested_port} on {clean_bind} is already in use. "
            "Stop the existing process or pass --port <other_port>."
        )

    for cand in range(requested_port + 1, requested_port + 21):
        if _is_port_free(clean_bind, cand):
            return clean_bind, cand, browser_host, True

    raise RuntimeError(
        f"No free port available near {requested_port} on {clean_bind} (checked +1..+20)."
    )


def _open_browser_when_ready(browser_url: str, probe_url: str) -> None:
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(probe_url, timeout=1.5)
            if resp.status_code == 200:
                webbrowser.open(browser_url)
                return
        except Exception:
            pass
        time.sleep(0.4)


@app.command()
def serve(
    host: str | None = typer.Option(None, help="Bind host (default from .env)"),
    port: int | None = typer.Option(None, help="Bind port (default from .env)"),
    auto_port: bool = typer.Option(
        True, "--auto-port/--no-auto-port", help="Automatically switch to a free port if busy"
    ),
    open_browser: bool = typer.Option(
        False, "--open-browser/--no-open-browser", help="Open Web UI once server is listening"
    ),
) -> None:
    """Start the local FastAPI + Web Console Dashboard."""
    settings = get_settings()
    req_host = host or settings.host
    req_port = port or settings.port
    try:
        bind_host, actual_port, browser_host, shifted = _resolve_bind_and_browser_url(
            req_host, req_port, auto_port=auto_port
        )
    except RuntimeError as exc:
        console.print(f"[red]Error:[/] {exc}")
        raise typer.Exit(code=1) from exc

    dist_index = Path(__file__).resolve().parent.parent / "frontend" / "dist" / "index.html"
    ui_mode = (
        "React + Tailwind Dashboard"
        if dist_index.exists()
        else "Built-in Zero-Dependency Web Console"
    )
    browser_url = f"http://{browser_host}:{actual_port}"
    localhost_url = f"http://localhost:{actual_port}"
    lines = [
        f"[bold green]Open Web UI:[/] [bold cyan]{browser_url}[/]  (or {localhost_url})",
        f"[bold]UI Mode:[/] {ui_mode}",
        f"[bold]LLM Config:[/] provider={settings.llm_provider} | model={settings.ollama_model} | ollama={settings.ollama_base_url}",
    ]
    if shifted:
        lines.insert(
            0,
            f"[yellow]Port {req_port} was already in use - switched automatically to free port {actual_port}.[/]",
        )
    if bind_host in {"0.0.0.0", "::"}:
        lines.append(
            f"[dim]Listening on all interfaces ({bind_host}:{actual_port}); open via {browser_url} in your browser.[/]"
        )

    console.print(Panel("\n".join(lines), title="Agent-Tasker v2.1 Web Interface", border_style="cyan"))

    if open_browser:
        threading.Thread(
            target=_open_browser_when_ready,
            args=(browser_url, f"{browser_url}/api/status"),
            daemon=True,
        ).start()

    uvicorn.run(
        "agent_tasker.api:app",
        host=bind_host,
        port=actual_port,
        reload=False,
    )


@app.command()
def run(goal: str = typer.Argument(..., help="Plain-English goal for the Supervisor Agent.")) -> None:
    """Assign an open-ended task in plain English to the Supervisor Agent."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    console.print(Panel.fit(f"[bold cyan]Goal:[/] {goal}", title="Agent-Tasker v2.1 Supervisor"))
    task = asyncio.run(orchestrator.run_task(goal))
    console.print(f"[bold]Task ID:[/] {task['id']} | [bold]Status:[/] {task['status']}")
    console.print(task.get("summary", {}).get("report_markdown", ""))


@app.command()
def inspect() -> None:
    """Inspect local OS health, packages (winget/choco/apt/brew), and Windows 10/11 PnP drivers."""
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
    try:
        updated = orchestrator.hitl.approve_request(approval_id)
    except (KeyError, ValueError, RuntimeError) as exc:
        console.print(f"[red]Error:[/] {exc}")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]Approved[/] {updated['id']}: {updated['execution_output']}")


@hitl_app.command("reject")
def hitl_reject(approval_id: str, reason: str = "Rejected via CLI") -> None:
    """Reject a queued SYSTEM_MUTATION request."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    try:
        updated = orchestrator.hitl.reject_request(approval_id, reason=reason)
    except (KeyError, ValueError, RuntimeError) as exc:
        console.print(f"[red]Error:[/] {exc}")
        raise typer.Exit(code=1) from exc
    console.print(f"[yellow]Rejected[/] {updated['id']}: {updated['execution_output']}")


@memory_app.command("search")
def memory_search(query: str) -> None:
    """Semantically search the persistent Vector Knowledge Graph."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    hits = orchestrator.knowledge_graph.semantic_search(query, top_k=5)
    for hit in hits:
        console.print(f"[cyan]{hit['score']:.3f}[/] {hit['title']} - {hit['source_url']}")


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
    try:
        res = orchestrator.restore_manager.execute_rollback(restore_id)
    except (KeyError, ValueError, RuntimeError) as exc:
        console.print(f"[red]Error:[/] {exc}")
        raise typer.Exit(code=1) from exc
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


@models_app.command("detect")
def models_detect() -> None:
    """Detect hardware (CPU, RAM, GPU/VRAM, laptop/desktop) and recommended multi-size model pack."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    hw = orchestrator.model_manager.detect_hardware_profile()
    plan = orchestrator.model_manager.build_install_plan(tier="auto", mode="pack", hardware=hw)
    console.print(
        Panel(
            f"OS: {hw['os_info']['display_os']} | Form Factor: {hw['form_factor'].upper()}\n"
            f"CPU: {hw['cpu_cores_logical']} threads | RAM: {hw['ram_total_gb']} GB | "
            f"GPU: {hw['gpu_name']} ({hw['vram_total_gb']} GB VRAM) | Free Disk: {hw['disk_free_gb']} GB\n"
            f"Recommended Tier: [bold cyan]{plan['resolved_tier']}[/] ({plan['tier_label']})\n"
            f"Models: {', '.join(plan['models_to_install'])} (Total ~{plan['total_download_gb']} GB)",
            title="Hardware & AI Model Profile",
            border_style="cyan",
        )
    )


@models_app.command("list")
def models_list() -> None:
    """List multi-size local AI model catalog and hardware compatibility."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    data = asyncio.run(orchestrator.model_manager.get_catalog_with_status())
    table = Table(title="Multi-Size Local AI Model Catalog")
    table.add_column("Model")
    table.add_column("Size Class")
    table.add_column("Disk GB")
    table.add_column("Min RAM / VRAM")
    table.add_column("Fits Hardware")
    table.add_column("Installed")
    for item in data["catalog"]:
        table.add_row(
            item["name"],
            f"{item['size_class']} ({item['parameters']})",
            str(item["size_gb"]),
            f"{item['min_ram_gb']}G / {item['min_vram_gb']}G",
            "YES" if item["fits_hardware"] else "NO",
            "YES" if item["installed"] else "NO",
        )
    console.print(table)


def _make_cli_pull_printer():
    last_state: dict[str, object] = {"key": None, "bucket": -1}

    def _on_progress(snap: dict[str, object]) -> None:
        model = str(snap.get("model") or "")
        status = str(snap.get("status") or "")
        pct = float(snap.get("percent") or 0.0)
        bucket = int(pct // 5)
        key = (model, status)
        if key == last_state["key"] and bucket == last_state["bucket"] and pct < 100.0:
            return
        last_state["key"] = key
        last_state["bucket"] = bucket
        idx = int(snap.get("pack_index") or 0)
        total = int(snap.get("pack_total") or 0)
        prefix = f"[{idx}/{total}] " if total > 1 and idx > 0 else ""
        comp_mb = float(snap.get("completed_mb") or 0.0)
        tot_mb = float(snap.get("total_mb") or 0.0)
        size_txt = f" ({comp_mb}/{tot_mb} MB)" if tot_mb > 0 else ""
        console.print(f"  {prefix}[cyan]{model}[/]: {status} {pct:.1f}%{size_txt}")

    return _on_progress


@models_app.command("auto-install")
def models_auto_install(
    tier: str = typer.Option("auto", help="auto|ultra_light|laptop|desktop|workstation|enthusiast|all_sizes"),
    mode: str = typer.Option("pack", help="pack (multi-size) or primary_only"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview install plan without pulling"),
    no_env: bool = typer.Option(False, "--no-env", help="Do not update .env"),
) -> None:
    """Automatically detect hardware and install a multi-size Ollama model pack."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    result = asyncio.run(
        orchestrator.model_manager.install_tier_pack(
            tier=tier,
            mode=mode,
            update_env=not no_env,
            dry_run=dry_run,
            progress_callback=None if dry_run else _make_cli_pull_printer(),
        )
    )
    console.print(
        f"[bold]Tier:[/] {result['plan']['resolved_tier']} | "
        f"[bold]Primary:[/] {result['active_primary_model']} | "
        f"[bold]Fast Worker:[/] {result['active_fast_model']}"
    )
    failed_any = False
    for r in result["results"]:
        st = r.get("status", "")
        if st == "FAILED":
            failed_any = True
        console.print(f"  - {r['model']}: {st} ({r.get('message', '')})")
    if failed_any and not dry_run:
        console.print(
            "[yellow]Tip:[/] You can start the web UI now and finish downloading models from the "
            "[bold]Local AI Models[/] tab (or run `ollama serve` then retry)."
        )


@models_app.command("pull")
def models_pull(
    model_name: str = typer.Argument(..., help="Ollama model tag, e.g. llama3.2:3b"),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    """Pull a specific Ollama model."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    res = asyncio.run(
        orchestrator.model_manager.pull_model(
            model_name,
            dry_run=dry_run,
            progress_callback=None if dry_run else _make_cli_pull_printer(),
        )
    )
    console.print(res)


@models_app.command("select")
def models_select(
    primary_model: str = typer.Argument(..., help="Primary Supervisor model tag"),
    fast: str | None = typer.Option(None, "--fast", help="Fast Worker model tag"),
    no_env: bool = typer.Option(False, "--no-env"),
) -> None:
    """Select active primary and fast worker models and persist to .env."""
    orchestrator = SupervisorOrchestrator(settings=get_settings())
    try:
        res = orchestrator.model_manager.set_active_models(
            primary_model=primary_model,
            fast_model=fast,
            update_env=not no_env,
        )
    except ValueError as exc:
        console.print(f"[red]Error:[/] {exc}")
        raise typer.Exit(code=1) from exc
    console.print(res)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
