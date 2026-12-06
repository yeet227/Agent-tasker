# AGENTS.md — Agent-Tasker Multi-Agent Architecture, Schemas & Safety Rules

> **Version:** 2.1.0 (Windows 10 & 11 Compatibility + Automated Multi-Size AI Model Provisioning)  
> **Orchestration Pattern:** Supervisor–Worker Swarm (LangGraph + Model Context Protocol [MCP])  
> **Primary Target OS:** Windows 10 & Windows 11 (`winget`, `choco` / PowerShell 5.1+ fallback, `pnputil`, `Checkpoint-Computer`, CIM/PowerShell), with cross-platform adapters for Linux (`apt`/`fwupdmgr`) and macOS (`brew`).

---

## 1. Agent Roles & Responsibilities

### 1.1 `SupervisorAgent` (Parallel Discovery Swarm Orchestrator)
- **Role:** Primary orchestrator and planner built on a LangGraph `StateGraph`.
- **Responsibilities:**
  1. **Ethical & Secret Gatekeeping:** Routes every incoming prompt through `EthicalGuardrailEngine` and `SecretCredentialProxy` before planning or spawning workers.
  2. **Swarm Resource Governance:** Checks `SwarmResourceGovernor` (RAM %, VRAM %, per-task token budget, and `MAX_CONCURRENT_WORKERS` semaphore) prior to dispatching workers.
  3. **Episodic Playbook Lookup:** Checks `PlaybookMemoryStore` for matching proven workarounds before decomposing a goal.
  4. **Parallel Discovery Swarm (4-Strategy Lateral Spreading):** On complex research goals, spawns up to 4 concurrent discovery workers with distinct strategies:
     - **Worker A (`official_docs`):** Official vendor documentation & REST APIs (`learn.microsoft.com`, `modelcontextprotocol.io`, Wikipedia REST API).
     - **Worker B (`github_repos`):** GitHub & open repositories (`github.com`, release manifests, open-source READMEs).
     - **Worker C (`web_archives`):** Wayback Machine & web archives (`archive.org/wayback/available`).
     - **Worker D (`search_operators`):** Targeted search operator queries (`site:`, `filetype:pdf`, structured queries) or Playwright JS rendering.
     - Merges and deduplicates findings across all strategies ranked by source confidence and cross-worker corroboration.
  5. **Verification, Knowledge Graph & Vault Sync:** Routes merged outputs through `VerifierCriticAgent`, indexes documents/entities into `LocalVectorKnowledgeGraph`, saves proven fallback paths into `PlaybookMemoryStore`, and exports Obsidian/VS Code Markdown notes via `MarkdownVaultExporter`.

### 1.2 `WebResearcherWorker` (`worker_type: "web_researcher"`)
- **Role:** Multi-strategy web search, HTML/PDF extraction, and structured synthesis specialist.
- **MCP Tools:** `search_and_extract_web` (`READ_ONLY`).
- **Behavior:**
  - Executes outbound HTTP requests exclusively through `OutboundRequestManager` (1 req/2s/domain, `robots.txt`, custom User-Agent, 429/503 backoff).
  - Supports strategy tagging (`official_docs`, `github_repos`, `web_archives`, `search_operators`) and autonomous adaptive fallback (`FALLBACK_TRIGGERED`).

### 1.3 `PlaywrightBrowserWorker` (`worker_type: "playwright_browser"`)
- **Role:** Sandboxed, rate-limited headless browser renderer for JavaScript-heavy web applications.
- **MCP Tools:** `render_dynamic_page` (`READ_ONLY`).
- **Behavior:**
  - Enforces `SecretCredentialProxy` (never accesses host browser profiles, cookies, or `Local State`) and `OutboundRequestManager` (`robots.txt` + 1 req/2s/domain slot acquisition) before launching an ephemeral, cookie-less Playwright Chromium context (`accept_downloads=False`, `service_workers="block"`).
  - Falls back cleanly to rate-limited HTTP DOM/JSON-LD extraction if browser binaries are unavailable in offline or headless setups.

### 1.4 `LinkMapperWorker` (`worker_type: "link_mapper"`)
- **Role:** Domain topology crawler and interactive link-graph builder.
- **MCP Tools:** `map_domain_links` (`READ_ONLY`).
- **Behavior:**
  - Crawls target domains via `OutboundRequestManager`, classifies `internal` vs. `external` links, calculates node degrees, and persists entities/edges to both `link_graphs` and the persistent `kg_relationships` Knowledge Graph.

### 1.5 `SystemInspectorWorker` (`worker_type: "system_inspector"`) & `MaintenanceAgent`
- **Role:** Windows 10 & Windows 11 local OS health, package, and device driver auditor + Pre-Flight Restore Point protector.
- **MCP Tools:**
  - Autonomous (`READ_ONLY`): `inspect_os_health`, `inspect_installed_packages`, `inspect_device_drivers`.
  - Gated (`SYSTEM_MUTATION`): `stage_package_update`, `stage_driver_update`, `stage_file_modification`.
- **Behavior:**
  - Inspects CPU, RAM, disk (`psutil`), Windows 10 vs. Windows 11 build (`build >= 22000`), outdated packages (`winget upgrade --include-unknown`, falling back to `choco outdated -r` or PowerShell registry inventory when `winget` is absent on Windows 10), and signed PnP drivers (`pnputil`, `Win32_PnPSignedDriver` with PowerShell 5.1 array safety).
  - **Pre-Flight Restore Point Hook:** Whenever a `SYSTEM_MUTATION` is approved by the user, `RestorePointManager` unconditionally creates a pre-flight OS restore point (`Enable-ComputerRestore` + `Checkpoint-Computer` on Windows 10/11, or file backup snapshot for file mutations) and attaches a one-click rollback command before executing the mutation.

### 1.6 `VerifierCriticAgent` (`worker_type: "verifier_agent"`)
- **Role:** Pre-delivery accuracy, checksum, and digital signature auditor.
- **MCP Tools:** `verify_research_claims`, `verify_update_integrity` (`READ_ONLY`).
- **Behavior:**
  - Audits synthesized research claims against retrieved source excerpts (`grounding_score`, `verified_claims`, `unverified_claims`).
  - Verifies SHA-256 checksums (`hashlib.sha256`) and publisher digital signatures (`Authenticode` / trusted publisher authorities) on proposed Windows 10/11 driver and software updates. Flags `CHECKSUM_MISMATCH` or `SIGNATURE_INVALID` immediately.

### 1.7 `LocalModelManager` (Hardware-Tiered Multi-Size AI Provisioner)
- **Role:** Detects Windows 10/11 edition, CPU threads, physical RAM, true 64-bit GPU VRAM, laptop vs. desktop enclosure, and free disk space, then automatically provisions a multi-size Ollama model pack (`1B–3B` small, `7B–8B` medium, `14B` large, `32B` XL) tailored to the machine.
- **Tiers:** `ultra_light`, `laptop`, `desktop`, `workstation`, `enthusiast`, and `all_sizes` with disk-space safety fallback and `.env` synchronization (`OLLAMA_MODEL`, `OLLAMA_FAST_MODEL`, `MODEL_TIER`).

---

## 2. Communication Schemas (JSON / Pydantic Contracts)

All Pass 1 schemas (`TaskAssignmentSchema`, `SubtaskSpecSchema`, `WorkerResultSchema`, `AdaptiveFallbackEventSchema`, `MCPToolCallSchema`, `HITLApprovalRequestSchema`) are preserved and extended with Pass 2 contracts:

### 2.1 `VerificationReportSchema`
```json
{
  "target_id": "string (task_id or approval_id)",
  "verification_type": "RESEARCH_CLAIMS | UPDATE_INTEGRITY",
  "status": "VERIFIED | PARTIAL | FLAGGED | CHECKSUM_MISMATCH | SIGNATURE_INVALID",
  "confidence": 0.94,
  "sha256_actual": "string | null",
  "sha256_expected": "string | null",
  "publisher_signature": "CN=Microsoft Corporation",
  "signature_verified": true,
  "verified_claims": ["string"],
  "unverified_claims": ["string"],
  "summary": "string"
}
```

### 2.2 `KnowledgeGraphDocumentSchema`
```json
{
  "doc_id": "uuid-v4",
  "task_id": "uuid-v4",
  "source_url": "string",
  "title": "string",
  "doc_type": "HTML | PDF | PLAYWRIGHT_DOM | INBOX_LOG | CACHED_DOC",
  "strategy": "official_docs | github_repos | web_archives | search_operators | inbox_watcher",
  "similarity_score": 0.87,
  "entities": ["string"]
}
```

### 2.3 `EpisodicPlaybookSchema`
```json
{
  "playbook_id": "uuid-v4",
  "slug": "string",
  "title": "string",
  "trigger_pattern": "string",
  "obstacle_type": "string",
  "workaround_steps": ["string"],
  "success_count": 1,
  "markdown_path": "./data/playbooks/<slug>.md",
  "json_path": "./data/playbooks/<slug>.json"
}
```

### 2.4 `RestorePointSchema`
```json
{
  "restore_point_id": "uuid-v4",
  "approval_id": "uuid-v4",
  "task_id": "uuid-v4",
  "description": "AgentTasker-PreFlight-<short_id>",
  "snapshot_command": "Checkpoint-Computer -Description ... -RestorePointType MODIFY_SETTINGS",
  "rollback_command": "winget uninstall ... | pnputil /delete-driver ...",
  "status": "CREATED | ROLLED_BACK | FAILED",
  "created_at": "ISO-8601 UTC"
}
```

### 2.5 `ResourceGovernorStatusSchema`
```json
{
  "max_concurrent_workers": 4,
  "max_ram_usage_percent": 85.0,
  "current_ram_percent": 22.4,
  "max_vram_usage_percent": 85.0,
  "current_vram_percent": 0.0,
  "per_task_token_budget": 16000,
  "credential_proxy_blocks": 0
}
```

---

## 3. Mandatory Safety, Governor & Memory Rules

### 3.1 Preserved Pass 1 Safety Rules
- **Per-Domain Rate Limit:** Strictly **max 1 request per 2.0 seconds per domain** across all workers including `PlaywrightBrowserWorker`.
- **Strict `robots.txt` Compliance & Custom `User-Agent`** on every HTTP and headless browser request.
- **Hardcoded Ethical Boundaries (`EthicalGuardrailEngine`):** Prohibits unauthorized access, auth bypass, credential stuffing, CAPTCHA bypass, and aggressive scraping.
- **HITL Gates (`HITLGatekeeper`):** All `SYSTEM_MUTATION` tools unconditionally pause in SQLite until explicit click approval.

### 3.2 Swarm Resource & Secret Governor Rules
1. **Hardware Caps:** `SwarmResourceGovernor` blocks spawning new parallel workers if system RAM exceeds `MAX_RAM_USAGE_PERCENT` or GPU VRAM exceeds `MAX_VRAM_USAGE_PERCENT`.
2. **Token Budgets:** Each task tracks estimated/actual LLM & tool tokens against `PER_TASK_TOKEN_BUDGET`; exceeding the budget raises `ResourceLimitExceededError` (`RESOURCE_GOVERNOR_THROTTLE`).
3. **Secret & Cookie Proxy Isolation (`SecretCredentialProxy`):**
   - Workers may **never** read `.env`, `.env.local`, `.git/config`, SSH keys, or local browser cookie/profile paths (`Cookies`, `Login Data`, `Local State`, `AppData/Local/Google/Chrome`, `AppData/Local/Microsoft/Edge`).
   - Any secret tokens (`sk-...`, `AIza...`, `ghp_...`, `xoxb-...`) are scrubbed before logging or persisting to Knowledge Graph / Markdown Vaults.

### 3.3 Pre-Flight Restore Point & Verifier Rules
1. **Integrity Audit:** Proposed software/driver mutations carry SHA-256 and publisher signature verification metadata audited by `VerifierCriticAgent`.
2. **Mandatory Pre-Flight Snapshot:** Approving any `SYSTEM_MUTATION` first invokes `RestorePointManager.create_preflight_restore_point(...)` before executing the command, storing an actionable one-click rollback command.

### 3.4 Background Watchers & Vault Sync
- **Scheduled Daemon:** Recurring tasks (`scheduled_jobs`) execute under the exact same ethical, rate-limit, resource-governor, and HITL constraints as interactive tasks.
- **Watched `inbox/` Folder:** Automatically summarizes, hashes (SHA-256), categorizes, renames, moves processed PDFs/logs to `inbox/processed/`, indexes them into `LocalVectorKnowledgeGraph`, and exports Obsidian-compatible `[[wiki-style]]` notes to `vault/`.
