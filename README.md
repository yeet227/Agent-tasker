# Agent-Tasker (v1 Foundation)

A **local-first, multi-agent personal assistant** designed for **Windows 11** desktop systems (with cross-platform Linux/macOS support). Built with **FastAPI**, **LangGraph**, **Model Context Protocol (MCP)** tool abstractions, **SQLite**, and a **React + Tailwind CSS** operator console.

## Key Capabilities

1. **Supervisor–Worker Orchestration (LangGraph + MCP)**
   - **Lateral Task Spreading:** Decomposes open-ended plain-English goals into parallel worker subtasks bounded by a configurable `MAX_CONCURRENT_WORKERS` semaphore and persisted in SQLite.
   - **Adaptive Fallback Reasoning:** When a worker hits a dead link (`404`), paywall (`403`/`402`), `robots.txt` block, or command error, it logs the obstacle (`FALLBACK_TRIGGERED`) and autonomously pivots to legitimate alternatives (official documentation indexes, Wayback Machine Availability API, or cached offline reference material).
2. **Initial MCP-Compatible Worker Toolsets**
   - **Web & Document Researcher (`WebResearcherWorker`):** Rate-limited web & PDF extraction synthesizing structured markdown reports with source citations.
   - **Link & Relationship Mapper (`LinkMapperWorker`):** Domain crawler mapping internal/external links and inbound/outbound node degrees, rendered in an interactive UI graph.
   - **Local System & Driver Inspector (`SystemInspectorWorker`):** Inspects OS health (`psutil`), installed packages (`winget` / `apt` / `brew`), and Windows 11 PnP drivers (`pnputil` / CIM) and drafts exact remediation commands.
3. **Mandatory Guardrails, Ethics & Rate Limiting**
   - **Global `OutboundRequestManager`:** Enforces **max 1 request per 2.0 seconds per domain**, strict `robots.txt` compliance, custom `User-Agent`, and exponential backoff on HTTP `429`/`503`.
   - **Hardcoded Ethical Guardrails:** Blocks unauthorized access, auth bypasses, credential stuffing, CAPTCHA circumvention, and aggressive scraping.
   - **Human-in-the-Loop (HITL) Gates:** Every tool is classified as `READ_ONLY` (autonomous) or `SYSTEM_MUTATION` (paused in the UI/CLI approval queue with exact command + risk summary until clicked).

---

## Quick Start (Windows 11)

```powershell
# Option 1: One-click Windows 11 PowerShell launcher
.\start.ps1
```

Or manually on Windows 11 / Linux / macOS:

```bash
cp .env.example .env
pip install -r requirements.txt

# Build React + Tailwind frontend
cd frontend && npm install && npm run build && cd ..

# Launch FastAPI server + dashboard on http://127.0.0.1:8000
python -m agent_tasker.cli serve
```

### CLI Usage

```bash
# Run an open-ended task from the terminal
python -m agent_tasker.cli run "Audit Windows 11 drivers and outdated winget packages, and map links on example.com"

# Inspect local OS health, packages, and drivers
python -m agent_tasker.cli inspect

# Review or act on HITL approval queue
python -m agent_tasker.cli hitl list
python -m agent_tasker.cli hitl approve <approval_id>
python -m agent_tasker.cli hitl reject <approval_id>
```

---

## Running Automated Tests

```bash
pytest -v
```

Tests verify:
- Per-domain 1 req / 2s rate limiting, cross-domain parallelism, `robots.txt` enforcement, custom `User-Agent`, and HTTP `429`/`503` exponential backoff.
- `READ_ONLY` autonomy vs. `SYSTEM_MUTATION` execution blocking, explicit approval/rejection flows, and hardcoded ethical guardrail blocks.
- LangGraph Supervisor lateral task spreading, concurrency caps, and adaptive fallback recovery.

---

## Architecture & Safety Documentation

See [`AGENTS.md`](./AGENTS.md) for agent roles, JSON communication schemas, and safety policies.
