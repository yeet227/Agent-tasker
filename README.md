# Agent-Tasker (v2.1 — Windows 10 & 11 + Automated Multi-Size AI Models)

A **local-first, multi-agent personal assistant** engineered for **Windows 10 and Windows 11** laptops and desktops (with cross-platform Linux/macOS support). Built with **FastAPI**, **LangGraph**, **Model Context Protocol (MCP)** tool abstractions, **Playwright**, **Ollama multi-size model automation**, **SQLite Vector Knowledge Graph**, and a **React + Tailwind CSS** operator console.

## Key Capabilities

1. **Windows 10 & Windows 11 Compatibility, Reliable Web UI & Multi-Size AI Models**
   - **Zero-Friction Startup (`start.ps1` / `start.bat`):** Written cleanly for PowerShell 5.1+ (Windows 10) and PowerShell 7+ (Windows 11), enforcing TLS 1.2, bypassing Microsoft Store Python stubs, auto-detecting Windows 10 vs. Windows 11 builds (`>= 22000`), automatically selecting a free port if `:8000` is busy, and opening the working `http://127.0.0.1:<port>` URL automatically (`-NoBrowser` disables auto-open).
   - **Always-On Web Console & Direct AI Chat:** Serves the React + Tailwind dashboard with strict `.js`/`.css` MIME types (unaffected by Windows registry `.js -> text/plain` issues), plus an automatic **built-in zero-dependency Web Console** fallback if Node.js is absent—featuring a dedicated **AI Assistant Chat** workspace to converse directly with your downloaded local Ollama models (with automatic installed-model fallback and Knowledge Graph grounding).
   - **Automated Hardware-Tiered AI Model Installer (`install_models.ps1`):** Detects CPU threads, RAM, true 64-bit GPU VRAM, laptop vs. desktop chassis, and free disk space—automatically installing Ollama (if missing), starting `ollama serve`, and streaming a **multi-size model pack** (smallest-first with live progress in both CLI and Web UI) suited to your hardware:

| Hardware Tier | Target Machine | Multi-Size Model Pack (`Primary` + `Fast Worker`) |
| --- | --- | --- |
| `ultra_light` | Budget Laptops (< 8 GB RAM) | `qwen2.5:1.5b` (Small 1.5B) + `llama3.2:1b` |
| `laptop` | Thin-and-Light Laptops (8–16 GB RAM, CPU/iGPU) | `llama3.2:3b` (Small 3B) + `qwen2.5:1.5b` + `phi3:mini` |
| `desktop` | Gaming / Performance Desktops (16–32 GB RAM / 8 GB VRAM) | `llama3.1:8b` (Medium 8B) + `llama3.2:3b` + `qwen2.5:7b` |
| `workstation` | Workstations (32+ GB RAM / 12–16 GB VRAM) | `qwen2.5:14b` (Large 14B) + `llama3.1:8b` + `qwen2.5-coder:14b` + `llama3.2:3b` |
| `enthusiast` | High-VRAM GPUs (22+ GB VRAM / 48+ GB RAM) | `qwen2.5:32b` (XL 32B) + `qwen2.5:14b` + `llama3.1:8b` + `llama3.2:3b` |
| `all_sizes` | Custom All-Sizes Pack | Small (`1.5B`/`3B`) + Medium (`8B`) + Large (`14B`) + XL (`32B` if hardware fits) |

2. **Multi-Strategy Swarming & Verification**
   - **4-Worker Parallel Discovery Swarm:** Complex research tasks spawn 4 concurrent strategies (`official_docs`, `github_repos`, `web_archives`, `search_operators`), merging and deduplicating findings by URL and content fingerprint.
   - **Sandboxed Playwright Worker:** Rate-limited, cookie-isolated headless browser rendering (`render_dynamic_page`) honoring `robots.txt` and per-domain rate limits.
   - **Verifier / Critic Agent:** Audits synthesized research claims against retrieved source excerpts and verifies SHA-256 checksums + publisher digital signatures (`Authenticode`) on proposed updates.

3. **Compounding Memory & Vault Sync**
   - **Persistent Local Vector Knowledge Graph:** Embeds documents and cross-project entity relationships in SQLite (`kg_documents`, `kg_relationships`) for cross-session semantic queries.
   - **Episodic Playbook Memory:** Saves proven adaptive fallback workarounds as reusable JSON + Markdown playbooks (`data/playbooks/`).
   - **Markdown Vault Export:** Automatically exports briefs, entity pages, and inbox digests to `./vault/` with Obsidian/VS Code `[[wiki-style]]` backlinks.

4. **Proactive Watchers, Hardware Protection & Preserved Pass 1 Guardrails**
   - **Background Scheduler & Watched `inbox/`:** Recurring maintenance/monitoring jobs (`scheduled_jobs`) and automatic summarization, SHA-256 hashing, categorization, and indexing for files dropped in `./inbox/`.
   - **Pre-Flight Restore Points & One-Click Rollback:** Approving any `SYSTEM_MUTATION` enables System Restore if needed, creates a native OS pre-flight snapshot (`Checkpoint-Computer` on Windows 10/11, or file backup), and attaches a one-click rollback command.
   - **Swarm Resource & Secret Governor:** Configurable concurrency caps, RAM/VRAM thresholds, per-task token budgets, and a `SecretCredentialProxy` blocking `.env` and browser cookie access.
   - **Global `OutboundRequestManager` & HITL Gates:** Max 1 req / 2.0s per domain, strict `robots.txt`, custom `User-Agent`, exponential backoff on HTTP `429`/`503`, hardcoded ethical blocks, and mandatory click-approval for all `SYSTEM_MUTATION` tools.

---

## Quick Start (Windows 10 & Windows 11)

```powershell
# Auto-detect Windows 10/11, setup Python venv, install Ollama + hardware-matched multi-size models, and launch Web UI
.\start.ps1

# Optional flags:
.\start.ps1 -ModelTier laptop          # Force laptop small-model pack
.\start.ps1 -ModelTier all_sizes       # Install Small + Medium + Large/XL multi-size pack
.\start.ps1 -NoBrowser                 # Start server without opening browser automatically
.\install_models.ps1 -ModelTier auto   # Standalone hardware detection + model provisioning
```

Or double-click `start.bat`.

### CLI Commands

```bash
python -m agent_tasker.cli models detect
python -m agent_tasker.cli models list
python -m agent_tasker.cli models auto-install --tier auto --mode pack
python -m agent_tasker.cli run "Research Model Context Protocol architecture across official docs and GitHub"
python -m agent_tasker.cli inspect
python -m agent_tasker.cli memory search "Model Context Protocol"
python -m agent_tasker.cli inbox scan
python -m agent_tasker.cli hitl list
python -m agent_tasker.cli restore list
```

## Running Automated Tests

```bash
pytest -v
```
