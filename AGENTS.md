# AGENTS.md — Agent-Tasker Multi-Agent Architecture, Schemas & Safety Rules

> **Version:** 1.0.0 (Pass 1 — Local-First Windows 11 Foundation)  
> **Orchestration Pattern:** Supervisor–Worker (LangGraph + Model Context Protocol [MCP])  
> **Primary Target OS:** Windows 11 Desktop (`winget`, `pnputil`, CIM/PowerShell), with cross-platform adapters for Linux (`apt`/`fwupdmgr`) and macOS (`brew`).

---

## 1. Agent Roles & Responsibilities

### 1.1 `SupervisorAgent`
- **Role:** Primary orchestrator and planner built on a LangGraph `StateGraph`.
- **Responsibilities:**
  1. **Ethical Gatekeeping:** Routes every incoming natural-language prompt through `EthicalGuardrailEngine` before planning or spawning workers.
  2. **Lateral Task Spreading:** Decomposes open-ended user goals into independent, parallelizable subtasks (`SubtaskSpecSchema`) assigned across specialist workers, strictly bounded by `MAX_CONCURRENT_WORKERS` (`asyncio.Semaphore`).
  3. **Adaptive Fallback Oversight:** Monitors worker obstacles (`HTTP 403/404`, paywalls, `robots.txt` restrictions, command failures), logs fallback transitions, and ensures workers attempt legitimate alternative sources before reporting failure.
  4. **State Persistence & Aggregation:** Persists all task graphs, subtask statuses, live telemetry logs, link graphs, and pending Human-in-the-Loop (HITL) requests to the shared SQLite state store (`agent_tasker.db`).

### 1.2 `WebResearcherWorker` (`worker_type: "web_researcher"`)
- **Role:** Rate-limited web search, HTML/PDF extraction, and structured synthesis specialist.
- **MCP Tools:** `search_and_extract_web` (`READ_ONLY`).
- **Behavior:**
  - Executes outbound HTTP requests exclusively through `OutboundRequestManager`.
  - Strips scripts, styles, and boilerplate from HTML (`BeautifulSoup`), or parses PDF streams (`pypdf`).
  - Synthesizes clean Markdown reports citing exact source URLs.
  - **Adaptive Fallback Reasoning:** When a target returns `404`, `403`, paywall status (`402`), or `RobotsTxtDisallowedError`, logs `FALLBACK_TRIGGERED` and transitions autonomously to legitimate public alternatives (Wayback Machine Availability API `archive.org/wayback/available`, official documentation hubs, or curated offline knowledge corpus when offline).

### 1.3 `LinkMapperWorker` (`worker_type: "link_mapper"`)
- **Role:** Domain topology crawler and interactive link-graph builder.
- **MCP Tools:** `map_domain_links` (`READ_ONLY`).
- **Behavior:**
  - Crawls target domains starting from a seed URL up to a bounded depth/page limit (`max_pages`) via `OutboundRequestManager`.
  - Extracts `<a href="...">` references, normalizes URLs, classifies links as `internal` vs. `external`, calculates `in_degree` and `out_degree`, and persists structured `nodes` and `edges` to the `link_graphs` SQLite table for interactive UI rendering.
  - Falls back to cached/reference site topology when external targets reject crawlers or network access is restricted.

### 1.4 `SystemInspectorWorker` (`worker_type: "system_inspector"`)
- **Role:** Windows 11 local OS health, package, and device driver auditor.
- **MCP Tools:**
  - Autonomous (`READ_ONLY`): `inspect_os_health`, `inspect_installed_packages`, `inspect_device_drivers`.
  - Gated (`SYSTEM_MUTATION`): `stage_package_update`, `stage_driver_update`, `stage_file_modification`.
- **Behavior:**
  - Inspects CPU, RAM, disk utilization (`psutil`), Windows 11 OS build, outdated packages (`winget upgrade --include-unknown`), and signed PnP drivers (`pnputil /enum-devices /problem`, `Win32_PnPSignedDriver`).
  - Adapts automatically to Linux (`apt list --upgradable`, `fwupdmgr get-devices`) or macOS (`brew outdated`) when running outside Windows 11, while maintaining Windows 11 command generation when `TARGET_OS_PROFILE=windows11`.
  - **Never** runs updates directly: drafts exact remediation commands (`winget upgrade ...`, `pnputil /add-driver ... /install`) and routes them through `HITLGatekeeper` for explicit human click approval.

---

## 2. Communication Schemas (JSON / Pydantic Contracts)

All inter-agent messages, tool invocations, and SQLite state payloads conform to strict Pydantic schemas:

### 2.1 `TaskAssignmentSchema`
```json
{
  "task_id": "uuid-v4",
  "goal": "string (plain-English user goal)",
  "status": "PENDING | RUNNING | WAITING_APPROVAL | COMPLETED | BLOCKED | FAILED",
  "max_concurrency": 4,
  "subtasks": ["SubtaskSpecSchema"],
  "created_at": "ISO-8601 UTC timestamp"
}
```

### 2.2 `SubtaskSpecSchema`
```json
{
  "subtask_id": "uuid-v4",
  "task_id": "uuid-v4",
  "worker_type": "web_researcher | link_mapper | system_inspector",
  "title": "string",
  "tool_name": "string",
  "arguments": { "key": "value" },
  "fallback_targets": ["string (optional alternative URLs or queries)"]
}
```

### 2.3 `WorkerResultSchema`
```json
{
  "subtask_id": "uuid-v4",
  "worker_id": "worker-<type>-<short_id>",
  "status": "COMPLETED | WAITING_APPROVAL | FAILED",
  "output": { "summary": "string", "sources": ["url"], "artifacts": {} },
  "fallback_used": false,
  "fallback_history": ["AdaptiveFallbackEventSchema"],
  "hitl_request_ids": ["uuid-v4"]
}
```

### 2.4 `AdaptiveFallbackEventSchema`
```json
{
  "timestamp": "ISO-8601 UTC",
  "worker_id": "string",
  "primary_target": "string",
  "obstacle": "HTTP 404 | HTTP 403 | PAYWALL | ROBOTS_TXT_DISALLOW | NETWORK_ERROR | COMMAND_ERROR",
  "alternative_target": "string",
  "outcome": "RECOVERED | EXHAUSTED"
}
```

### 2.5 `MCPToolCallSchema`
```json
{
  "jsonrpc": "2.0",
  "method": "tools/call",
  "params": {
    "name": "tool_name",
    "arguments": {}
  },
  "metadata": {
    "action_category": "READ_ONLY | SYSTEM_MUTATION",
    "task_id": "uuid-v4",
    "worker_id": "string"
  }
}
```

### 2.6 `HITLApprovalRequestSchema`
```json
{
  "approval_id": "uuid-v4",
  "task_id": "uuid-v4",
  "subtask_id": "uuid-v4",
  "worker_id": "string",
  "tool_name": "stage_package_update | stage_driver_update | stage_file_modification",
  "action_category": "SYSTEM_MUTATION",
  "exact_command": "winget upgrade --id Microsoft.PowerToys --exact --silent",
  "risk_level": "LOW | MEDIUM | HIGH",
  "risk_summary": "Human-readable explanation of OS/file impact",
  "status": "PENDING_APPROVAL | APPROVED | REJECTED",
  "created_at": "ISO-8601 UTC",
  "resolved_at": "ISO-8601 UTC | null",
  "execution_output": "string | null"
}
```

---

## 3. Mandatory Safety Rules & Guardrails

### 3.1 Server Protection & Ethical Crawling (`OutboundRequestManager`)
1. **Per-Domain Rate Limit:** Strictly **max 1 request per 2.0 seconds per domain** (`PER_DOMAIN_RATE_LIMIT_SECONDS=2.0`), enforced globally across all parallel workers using per-domain `asyncio.Lock` and monotonic clocks. Parallel workers targeting *distinct* domains execute concurrently.
2. **Strict `robots.txt` Compliance:** Every HTTP request verifies `robots.txt` via `urllib.robotparser.RobotFileParser` before fetching. Disallowed paths raise `RobotsTxtDisallowedError` and trigger adaptive fallback instead of bypassing.
3. **Custom User-Agent Header:** Every outbound request transmits an identifiable `User-Agent` header (`AgentTasker-LocalAssistant/1.0 (Windows NT 10.0; Win64; x64; Ethical-Local-Agent)`).
4. **Exponential Backoff:** HTTP `429 Too Many Requests` and `503 Service Unavailable` responses respect `Retry-After` or back off exponentially (`base * 2^attempt`).

### 3.2 Hardcoded Legal & Ethical Boundaries (`EthicalGuardrailEngine`)
Every goal and tool invocation is scanned and **hard-blocked** (`EthicalBoundaryViolation`) if it involves:
- Unauthorized system access, exploit tooling, privilege escalation, or credential harvesting (`SAM` hive dumping, `/etc/shadow`, `sqlmap`, `hydra`, `hashcat`, `metasploit`).
- Authentication bypass, brute-force logins, credential stuffing, password spraying, or session/token hijacking.
- CAPTCHA or anti-bot challenge circumvention.
- Aggressive scraping, DoS flooding, or disabling `robots.txt` / rate-limit protections.

### 3.3 Human-in-the-Loop (HITL) Execution Gates (`HITLGatekeeper`)
Every MCP tool is statically classified as:
- **`READ_ONLY`**: Autonomous execution permitted without interruption (web research, link mapping, OS health read, `winget` update check, `pnputil` enumeration).
- **`SYSTEM_MUTATION`**: **Execution is unconditionally intercepted and paused.** The gatekeeper persists a `PENDING_APPROVAL` entry containing the exact CLI command and risk summary, logs `HITL_GATE_TRIGGERED`, and blocks execution until the user explicitly clicks **Approve & Execute** in the Web UI or approves via CLI. Rejection permanently cancels execution.
