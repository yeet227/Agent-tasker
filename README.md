# Agent-Tasker (v2.0 — Pass 2 Complete)

A **local-first, multi-agent personal assistant** designed for **Windows 11** desktop systems (with cross-platform Linux/macOS support). Built with **FastAPI**, **LangGraph**, **Model Context Protocol (MCP)** tool abstractions, **Playwright**, **SQLite Vector Knowledge Graph**, and a **React + Tailwind CSS** operator console.

## Key Capabilities

1. **Multi-Strategy Swarming & Verification**
   - **4-Worker Parallel Discovery Swarm:** Complex research tasks spawn 4 concurrent strategies (`official_docs`, `github_repos`, `web_archives`, `search_operators`), merging and deduplicating findings by URL and content fingerprint.
   - **Sandboxed Playwright Worker:** Rate-limited, cookie-isolated headless browser rendering (`render_dynamic_page`) honoring `robots.txt` and per-domain rate limits.
   - **Verifier / Critic Agent:** Audits synthesized research claims against retrieved source excerpts and verifies SHA-256 checksums + publisher digital signatures (`Authenticode`) on proposed updates.
2. **Compounding Memory & Vault Sync**
   - **Persistent Local Vector Knowledge Graph:** Embeds documents and cross-project entity relationships in SQLite (`kg_documents`, `kg_relationships`) for cross-session semantic queries.
   - **Episodic Playbook Memory:** Saves proven adaptive fallback workarounds as reusable JSON + Markdown playbooks (`data/playbooks/`).
   - **Markdown Vault Export:** Automatically exports briefs, entity pages, and inbox digests to `./vault/` with Obsidian/VS Code `[[wiki-style]]` backlinks.
3. **Proactive Watchers & Hardware Protection**
   - **Background Scheduler & Watched `inbox/`:** Recurring maintenance/monitoring jobs (`scheduled_jobs`) and automatic summarization, SHA-256 hashing, categorization, and indexing for files dropped in `./inbox/`.
   - **Pre-Flight Restore Points & One-Click Rollback:** Approving any `SYSTEM_MUTATION` creates a native OS pre-flight snapshot (`Checkpoint-Computer` on Windows 11, or file backup) and attaches a one-click rollback command.
   - **Swarm Resource & Secret Governor:** Configurable concurrency caps, RAM/VRAM thresholds, per-task token budgets, and a `SecretCredentialProxy` blocking `.env` and browser cookie access.
4. **Preserved Pass 1 Guardrails**
   - **Global `OutboundRequestManager`:** Max 1 req / 2.0s per domain, strict `robots.txt`, custom `User-Agent`, and exponential backoff on HTTP `429`/`503`.
   - **Hardcoded Ethical Boundaries & HITL Gates:** All `SYSTEM_MUTATION` tools unconditionally pause until clicked.

---

## Quick Start (Windows 11)

```powershell
.\start.ps1
```

Or manually:

```bash
cp .env.example .env
pip install -r requirements.txt
playwright install chromium

cd frontend && npm install && npm run build && cd ..
python -m agent_tasker.cli serve
```

### CLI Commands

```bash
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
