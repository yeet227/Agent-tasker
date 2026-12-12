import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Activity,
  Bot,
  BookOpen,
  CheckCircle2,
  Cpu,
  Gauge,
  GitBranch,
  Layers,
  Lock,
  MessageSquare,
  Play,
  ShieldCheck,
  Sparkles,
  Terminal,
  AlertTriangle,
} from "lucide-react";
import LinkGraphCanvas from "./components/LinkGraphCanvas";
import HITLQueuePanel from "./components/HITLQueuePanel";
import SystemInspectorPanel from "./components/SystemInspectorPanel";
import LiveLogsPanel from "./components/LiveLogsPanel";
import MemoryVaultPanel from "./components/MemoryVaultPanel";
import WatchersGovernorPanel from "./components/WatchersGovernorPanel";
import ModelHubPanel from "./components/ModelHubPanel";
import AIChatPanel from "./components/AIChatPanel";

const PRESET_GOALS = [
  {
    label: "4-Worker Parallel Discovery Swarm + Verifier & Vault",
    goal: "Research Model Context Protocol multi-agent architecture across official docs, GitHub, and archives, verify claims, and export to vault.",
  },
  {
    label: "Windows 10/11 Driver & Package Audit + Stage Updates",
    goal: "Audit Windows 10/11 system health, outdated winget or choco packages, and PnP device drivers, and stage recommended updates for approval.",
  },
  {
    label: "Playwright Dynamic Render + Link Map",
    goal: "Use Playwright to render https://example.com and map links cleanly.",
  },
];

const STATUS_CHIP = {
  COMPLETED: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  RUNNING: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  WAITING_APPROVAL: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  BLOCKED: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  FAILED: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  PENDING: "bg-slate-700/40 text-slate-300 border-slate-600",
};

async function apiJson(url, options = {}) {
  const res = await fetch(url, options);
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    const detail = (data && (data.detail || data.message || data.error)) || `HTTP ${res.status} (${url})`;
    throw new Error(detail);
  }
  return data;
}

export default function App() {
  const [activeTab, setActiveTab] = useState("workers");
  const [goalInput, setGoalInput] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [statusData, setStatusData] = useState(null);
  const [tasks, setTasks] = useState([]);
  const [workers, setWorkers] = useState([]);
  const [logs, setLogs] = useState([]);
  const [graphs, setGraphs] = useState([]);
  const [hitlItems, setHitlItems] = useState([]);
  const [restorePoints, setRestorePoints] = useState([]);
  const [systemData, setSystemData] = useState(null);
  const [modelCatalog, setModelCatalog] = useState(null);
  const [previewPlan, setPreviewPlan] = useState(null);
  const [busyModel, setBusyModel] = useState(null);
  const [pullProgress, setPullProgress] = useState(null);
  const [startingOllama, setStartingOllama] = useState(false);
  const [selectedChatModel, setSelectedChatModel] = useState("");
  const [apiOffline, setApiOffline] = useState(false);
  const [kgSearchResults, setKgSearchResults] = useState([]);
  const [kgOverview, setKgOverview] = useState(null);
  const [playbooks, setPlaybooks] = useState([]);
  const [vaultFiles, setVaultFiles] = useState([]);
  const [jobs, setJobs] = useState([]);
  const [inboxItems, setInboxItems] = useState([]);
  const [inspectorLoading, setInspectorLoading] = useState(false);
  const [crawling, setCrawling] = useState(false);
  const [busyHitlId, setBusyHitlId] = useState(null);
  const [banner, setBanner] = useState(null);
  const isPollingRef = useRef(false);
  const prevPullActiveRef = useRef(false);
  const inspectorFetchedRef = useRef(false);

  const fetchAll = useCallback(async () => {
    if (isPollingRef.current) return;
    isPollingRef.current = true;
    try {
      const settled = await Promise.allSettled([
        fetch("/api/status"),
        fetch("/api/tasks"),
        fetch("/api/workers"),
        fetch("/api/logs?limit=120"),
        fetch("/api/link-graphs"),
        fetch("/api/hitl"),
        fetch("/api/restore-points"),
        fetch("/api/memory/search"),
        fetch("/api/memory/playbooks"),
        fetch("/api/memory/vault"),
        fetch("/api/watchers/jobs"),
        fetch("/api/watchers/inbox"),
        fetch("/api/models/catalog"),
        fetch("/api/models/pull-status"),
      ]);

      const jsonIfOk = async (entry) => {
        if (entry.status === "fulfilled" && entry.value && entry.value.ok) {
          return entry.value.json();
        }
        return null;
      };

      const sJson = await jsonIfOk(settled[0]);
      if (sJson) {
        setStatusData(sJson);
        setApiOffline(false);
      } else {
        setApiOffline(true);
      }

      const [tJson, wJson, lJson, gJson, hJson, rJson, mJson, pJson, vJson, jJson, iJson, mcJson, psJson] =
        await Promise.all(settled.slice(1).map(jsonIfOk));

      if (tJson) setTasks(tJson);
      if (wJson) setWorkers(wJson);
      if (lJson) setLogs(lJson);
      if (gJson) setGraphs(gJson);
      if (hJson) setHitlItems(hJson);
      if (rJson) setRestorePoints(rJson);
      if (mJson) setKgOverview(mJson.overview);
      if (pJson) setPlaybooks(pJson);
      if (vJson) setVaultFiles(vJson);
      if (jJson) setJobs(jJson);
      if (iJson) setInboxItems(iJson);
      if (mcJson) setModelCatalog(mcJson);
      if (psJson) {
        setPullProgress(psJson);
        if (prevPullActiveRef.current && !psJson.active) {
          if (psJson.error) {
            setBanner({
              type: "error",
              text: `Model download error (${psJson.model || "model"}): ${psJson.error}`,
            });
          } else {
            setBanner({
              type: "success",
              text: `Local AI model ready (${psJson.model || "pack complete"}). Open AI Assistant Chat to use it!`,
            });
          }
        }
        prevPullActiveRef.current = Boolean(psJson.active);
      }
    } catch {
      setApiOffline(true);
    } finally {
      isPollingRef.current = false;
    }
  }, []);

  const fetchSystemInspector = useCallback(async () => {
    setInspectorLoading(true);
    try {
      const data = await apiJson("/api/system-inspector");
      setSystemData(data);
    } catch (err) {
      setBanner({ type: "error", text: `System inspection failed: ${err.message}` });
    } finally {
      setInspectorLoading(false);
    }
  }, []);

  const isPullActive = Boolean(pullProgress?.active);

  useEffect(() => {
    fetchAll();
    const timer = setInterval(fetchAll, isPullActive ? 1500 : 4000);
    return () => clearInterval(timer);
  }, [fetchAll, isPullActive]);

  useEffect(() => {
    if (activeTab === "inspector" && !inspectorFetchedRef.current) {
      inspectorFetchedRef.current = true;
      fetchSystemInspector();
    }
  }, [activeTab, fetchSystemInspector]);

  const handleAssignTask = async (e) => {
    e.preventDefault();
    if (!goalInput.trim() || submitting) return;
    setSubmitting(true);
    setBanner(null);
    try {
      const data = await apiJson("/api/tasks", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ goal: goalInput.trim(), wait_for_completion: true }),
      });
      if (data.status === "BLOCKED") {
        setBanner({
          type: "error",
          text: `Blocked by Guardrail: ${data.summary?.reason || "Prohibited action"}`,
        });
      } else if (data.status === "FAILED") {
        setBanner({
          type: "error",
          text: `Task Failed: ${data.summary?.reason || "Execution error"}`,
        });
      } else if (data.status === "WAITING_APPROVAL") {
        setBanner({
          type: "warning",
          text: "Task paused at HITL Gate — verify checksums & create restore point in HITL Queue.",
        });
      } else {
        setBanner({
          type: "success",
          text: `Task completed (${data.subtasks?.length || 0} swarm workers, ${
            data.summary?.kg_indexed_count ?? 0
          } KG docs indexed, exported to Vault).`,
        });
      }
      setGoalInput("");
      await fetchAll();
    } catch (err) {
      setBanner({ type: "error", text: `Task submission failed: ${err.message}` });
    } finally {
      setSubmitting(false);
    }
  };

  const handleApproveHitl = async (id) => {
    setBusyHitlId(id);
    try {
      const res = await apiJson(`/api/hitl/${id}/approve`, { method: "POST" });
      if (res.status === "FAILED") {
        setBanner({
          type: "error",
          text: `Approved mutation failed: ${res.execution_output || "Execution error"}`,
        });
      } else {
        setBanner({
          type: "success",
          text: `Approved & executed [${id.slice(0, 8)}] with Pre-Flight Restore Point.`,
        });
      }
      await fetchAll();
    } catch (err) {
      setBanner({ type: "error", text: `HITL approval failed: ${err.message}` });
    } finally {
      setBusyHitlId(null);
    }
  };

  const handleRejectHitl = async (id) => {
    setBusyHitlId(id);
    try {
      await apiJson(`/api/hitl/${id}/reject`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason: "Rejected by user from Web UI" }),
      });
      setBanner({ type: "warning", text: `Rejected HITL mutation [${id.slice(0, 8)}].` });
      await fetchAll();
    } catch (err) {
      setBanner({ type: "error", text: `HITL rejection failed: ${err.message}` });
    } finally {
      setBusyHitlId(null);
    }
  };

  const handleRollbackHitl = async (id) => {
    setBusyHitlId(id);
    try {
      const rp = await apiJson(`/api/hitl/${id}/rollback`, { method: "POST" });
      if (rp.status === "FAILED") {
        setBanner({
          type: "error",
          text: `Rollback failed: ${rp.rollback_output || "Restore point rollback error"}`,
        });
      } else {
        setBanner({
          type: "warning",
          text: "Executed one-click rollback via Pre-Flight Restore Point.",
        });
      }
      await fetchAll();
    } catch (err) {
      setBanner({ type: "error", text: `Rollback failed: ${err.message}` });
    } finally {
      setBusyHitlId(null);
    }
  };

  const handleStageMutation = async (toolName, args) => {
    try {
      await apiJson("/api/system-inspector/stage", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tool_name: toolName, arguments: args }),
      });
      await fetchAll();
      setActiveTab("hitl");
      setBanner({
        type: "warning",
        text: "Mutation staged in HITL Approval Queue with Verifier integrity check.",
      });
    } catch (err) {
      setBanner({ type: "error", text: `Staging mutation failed: ${err.message}` });
    }
  };

  const handleCrawl = async (url) => {
    setCrawling(true);
    try {
      await apiJson("/api/link-graphs/crawl", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url, max_pages: 3 }),
      });
      setBanner({ type: "success", text: `Crawled link topology for ${url}.` });
      await fetchAll();
    } catch (err) {
      setBanner({ type: "error", text: `Crawl failed: ${err.message}` });
    } finally {
      setCrawling(false);
    }
  };

  const handleSearchMemory = async (query) => {
    try {
      const data = await apiJson(
        `/api/memory/search?q=${encodeURIComponent(query)}&top_k=8`
      );
      setKgSearchResults(data.results || []);
      setKgOverview(data.overview);
    } catch (err) {
      setBanner({ type: "error", text: `Knowledge Graph search failed: ${err.message}` });
    }
  };

  const handleUpdateGovernor = async (payload) => {
    try {
      await apiJson("/api/governor", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      setBanner({ type: "success", text: "Updated Swarm Resource Governor caps." });
      await fetchAll();
    } catch (err) {
      setBanner({ type: "error", text: `Failed to update governor caps: ${err.message}` });
    }
  };

  const handleRunJob = async (jobId) => {
    setBanner({ type: "warning", text: "Executing scheduled daemon job..." });
    try {
      await apiJson(`/api/watchers/jobs/${jobId}/run`, { method: "POST" });
      setBanner({ type: "success", text: "Scheduled job finished and persisted." });
      await fetchAll();
    } catch (err) {
      setBanner({ type: "error", text: `Scheduled job failed: ${err.message}` });
    }
  };

  const handleToggleJob = async (jobId, enabled) => {
    try {
      await apiJson(`/api/watchers/jobs/${jobId}/toggle?enabled=${enabled}`, {
        method: "POST",
      });
      await fetchAll();
    } catch (err) {
      setBanner({ type: "error", text: `Failed to toggle job: ${err.message}` });
    }
  };

  const handleDropInboxSample = async (filename, content) => {
    try {
      await apiJson("/api/watchers/inbox/drop", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ filename, content, auto_scan: true }),
      });
      setBanner({
        type: "success",
        text: `Dropped '${filename}' -> summarized, hashed, organized, and indexed into Knowledge Graph.`,
      });
      await fetchAll();
    } catch (err) {
      setBanner({ type: "error", text: `Inbox drop failed: ${err.message}` });
    }
  };

  const handleScanInbox = async () => {
    try {
      const data = await apiJson("/api/watchers/inbox/scan", { method: "POST" });
      setBanner({
        type: "success",
        text: `Scanned inbox/: processed ${data.processed_count ?? 0} file(s).`,
      });
      await fetchAll();
    } catch (err) {
      setBanner({ type: "error", text: `Inbox scan failed: ${err.message}` });
    }
  };

  const handlePreviewPlan = async (tier, mode) => {
    setBusyModel("__preview__");
    try {
      const data = await apiJson(
        `/api/models/plan?tier=${encodeURIComponent(tier)}&mode=${encodeURIComponent(mode)}`
      );
      setPreviewPlan(data.plan);
      const models = (data.plan?.models_to_install || []).join(", ");
      setBanner({
        type: "warning",
        text: `Dry-Run Plan (${data.plan?.resolved_tier}): ${models} (~${data.plan?.total_download_gb} GB)`,
      });
    } catch (err) {
      setBanner({
        type: "error",
        text: `Failed to preview model plan: ${err.message}`,
      });
    } finally {
      setBusyModel(null);
    }
  };

  const handleAutoInstallModels = async (tier, mode, dryRun) => {
    setBusyModel("__pack__");
    try {
      const data = await apiJson("/api/models/auto-install", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          tier,
          mode,
          dry_run: dryRun,
          update_env: !dryRun,
          background: !dryRun,
        }),
      });
      if (dryRun) {
        setPreviewPlan(data.plan);
        const models = (data.plan?.models_to_install || []).join(", ");
        setBanner({
          type: "warning",
          text: `Dry-Run Plan (${data.plan?.resolved_tier}): ${models} (~${data.plan?.total_download_gb} GB)`,
        });
      } else {
        setPullProgress(data.progress || { active: true, mode: "pack", status: "starting" });
        prevPullActiveRef.current = true;
        setBanner({
          type: "warning",
          text: "Started background download for hardware-matched AI model pack — watch live progress below.",
        });
      }
      await fetchAll();
    } catch (err) {
      setBanner({
        type: "error",
        text: `Model provisioning request failed: ${err.message}`,
      });
    } finally {
      setBusyModel(null);
    }
  };

  const handlePullModel = async (modelName) => {
    setBusyModel(modelName);
    try {
      const data = await apiJson("/api/models/pull", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model_name: modelName, dry_run: false, background: true }),
      });
      setPullProgress(
        data.progress || { active: true, mode: "single", model: modelName, status: "starting" }
      );
      prevPullActiveRef.current = true;
      setBanner({
        type: "warning",
        text: `Downloading '${modelName}' in background — watch live progress below.`,
      });
      await fetchAll();
    } catch (err) {
      setBanner({
        type: "error",
        text: `Pull model failed: ${err.message}`,
      });
    } finally {
      setBusyModel(null);
    }
  };

  const handleStartOllama = async () => {
    setStartingOllama(true);
    try {
      const data = await apiJson("/api/models/start-ollama", { method: "POST" });
      if (data.running) {
        setBanner({
          type: "success",
          text: `Local Ollama daemon is ONLINE at ${data.base_url} (${(data.installed_models || []).length} model(s) ready).`,
        });
      } else if (!data.binary_found) {
        setBanner({
          type: "error",
          text: "Ollama is not installed on this PC yet. Run .\\install_models.ps1 or install from https://ollama.com/download.",
        });
      } else {
        setBanner({
          type: "warning",
          text: data.start_error
            ? `Failed to start Ollama: ${data.start_error}`
            : "Ollama daemon did not answer on port 11434 yet. Check if Ollama is starting or run 'ollama serve'.",
        });
      }
      await fetchAll();
    } catch (err) {
      setBanner({ type: "error", text: `Start Ollama failed: ${err.message}` });
    } finally {
      setStartingOllama(false);
    }
  };

  const handleSendChat = async (payload) => {
    return apiJson("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  };

  const handleChatWithModel = (modelName) => {
    setSelectedChatModel(modelName);
    setActiveTab("chat");
  };

  const handleSelectModels = async (primaryModel, fastModel) => {
    try {
      const data = await apiJson("/api/models/select", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          primary_model: primaryModel,
          fast_model: fastModel,
          update_env: true,
        }),
      });
      setModelCatalog((prev) =>
        prev
          ? {
              ...prev,
              active_primary_model: data.active_primary_model,
              active_fast_model: data.active_fast_model,
            }
          : prev
      );
      setStatusData((prev) =>
        prev
          ? {
              ...prev,
              llm: {
                ...(prev.llm || {}),
                model: data.active_primary_model,
                fast_model: data.active_fast_model,
              },
            }
          : prev
      );
      setBanner({
        type: "success",
        text: `Updated active models: Primary=${data.active_primary_model}, Fast=${data.active_fast_model} (saved to .env).`,
      });
      await fetchAll();
    } catch (err) {
      setBanner({
        type: "error",
        text: `Failed to update active models: ${err.message}`,
      });
    }
  };

  const pendingHitlCount = hitlItems.filter((h) => h.status === "PENDING_APPROVAL").length;
  const activeWorkersCount = workers.filter((w) => w.status === "RUNNING").length;
  const latestTask = tasks[0] || null;

  return (
    <div className="min-h-screen bg-[#090d16] text-slate-100">
      {/* Top Operator Bar */}
      <header className="sticky top-0 z-20 border-b border-slate-800/90 bg-[#0b101b]/95 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-5 py-3.5">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg border border-sky-500/40 bg-sky-500/10 text-sky-400">
              <Bot className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-base font-bold tracking-tight text-slate-100">
                Agent-Tasker{" "}
                <span className="font-mono text-xs font-medium text-sky-400">
                  {statusData?.version ? `v${statusData.version}` : "v2.1"}
                </span>
              </h1>
              <p className="text-xs text-slate-400">
                Windows 10 &amp; 11 Multi-Strategy Swarm · Multi-Size AI Models · Vector KG · Restore Points
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2.5 text-xs">
            <div className="flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1.5 font-mono text-slate-300">
              <Cpu className="h-3.5 w-3.5 text-sky-400" />
              <span>
                {statusData?.llm?.provider || "ollama"} ({statusData?.llm?.model || "local"})
              </span>
            </div>
            <div className="flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-900 px-2.5 py-1.5 font-mono text-slate-300">
              <ShieldCheck className="h-3.5 w-3.5 text-emerald-400" />
              <span>
                1 req / {statusData?.guardrails?.per_domain_rate_limit_seconds ?? 2}s · RAM{" "}
                {statusData?.governor?.current_ram_percent ?? 0}%
              </span>
            </div>
            <button
              type="button"
              onClick={() => setActiveTab("hitl")}
              className={`flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 font-mono font-semibold transition ${
                pendingHitlCount > 0
                  ? "border-amber-500/50 bg-amber-500/15 text-amber-300"
                  : "border-slate-800 bg-slate-900 text-slate-300"
              }`}
            >
              <Lock className="h-3.5 w-3.5" />
              <span>HITL Queue: {pendingHitlCount}</span>
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-7xl space-y-5 px-5 py-6">
        {apiOffline && (
          <div className="flex items-center gap-2 rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-2.5 text-xs text-rose-200">
            <AlertTriangle className="h-4 w-4 shrink-0 text-rose-400" />
            <span>
              Cannot reach the local Agent-Tasker backend API (/api/status). Make sure the server window (`start.ps1` or `agent_tasker.cli serve`) is still running.
            </span>
          </div>
        )}

        {/* Natural Language Command Center */}
        <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <form onSubmit={handleAssignTask} className="flex flex-col gap-3 sm:flex-row">
            <div className="relative flex-1">
              <Terminal className="pointer-events-none absolute left-3.5 top-3.5 h-4 w-4 text-sky-400" />
              <input
                id="task-goal-input"
                type="text"
                value={goalInput}
                onChange={(e) => setGoalInput(e.target.value)}
                placeholder="Assign an open-ended goal in plain English (spawns 4-strategy Parallel Discovery Swarm or Windows 10/11 Audit)..."
                className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2.5 pl-10 pr-4 text-sm text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
              />
            </div>
            <button
              id="submit-task-btn"
              type="submit"
              disabled={submitting || !goalInput.trim()}
              className="inline-flex items-center justify-center gap-2 rounded-lg bg-sky-600 px-5 py-2.5 text-sm font-semibold text-white transition hover:bg-sky-500 disabled:opacity-50"
            >
              <Play className="h-4 w-4" />
              {submitting ? "Swarming..." : "Dispatch Supervisor"}
            </button>
          </form>

          <div className="mt-3 flex flex-wrap items-center gap-2">
            <span className="text-[11px] font-medium text-slate-500">Quick Missions:</span>
            {PRESET_GOALS.map((preset) => (
              <button
                key={preset.label}
                type="button"
                onClick={() => setGoalInput(preset.goal)}
                className="rounded-md border border-slate-800 bg-slate-950 px-2.5 py-1 text-[11px] text-slate-300 transition hover:border-sky-500/40 hover:text-sky-300"
              >
                {preset.label}
              </button>
            ))}
          </div>

          {banner && (
            <div
              className={`mt-3 flex items-center gap-2 rounded-lg border px-3 py-2 text-xs ${
                banner.type === "error"
                  ? "border-rose-500/40 bg-rose-500/10 text-rose-300"
                  : banner.type === "warning"
                  ? "border-amber-500/40 bg-amber-500/10 text-amber-300"
                  : "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
              }`}
            >
              {banner.type === "success" ? (
                <CheckCircle2 className="h-4 w-4 shrink-0" />
              ) : (
                <AlertTriangle className="h-4 w-4 shrink-0" />
              )}
              <span>{banner.text}</span>
            </div>
          )}
        </section>

        {/* Navigation Tabs */}
        <nav className="flex flex-wrap items-center gap-2 border-b border-slate-800 pb-3">
          {[
            { id: "workers", label: "Swarm & Reports", icon: Layers, count: workers.length },
            { id: "chat", label: "AI Assistant Chat", icon: MessageSquare },
            { id: "models", label: "Local AI Models", icon: Sparkles, count: modelCatalog?.catalog?.length },
            { id: "hitl", label: "HITL & Restore Points", icon: Lock, count: pendingHitlCount },
            { id: "memory", label: "Memory & Vault", icon: BookOpen, count: vaultFiles.length },
            { id: "watchers", label: "Watchers & Governor", icon: Gauge, count: jobs.length },
            { id: "graph", label: "Link-Graph", icon: GitBranch, count: graphs.length },
            { id: "inspector", label: "Windows 10/11 Inspector", icon: Cpu },
            { id: "logs", label: "Live Logs", icon: Activity, count: logs.length },
          ].map((tab) => {
            const Icon = tab.icon;
            const active = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                id={`tab-${tab.id}`}
                type="button"
                onClick={() => setActiveTab(tab.id)}
                className={`inline-flex items-center gap-2 rounded-lg border px-3 py-2 text-xs font-semibold transition ${
                  active
                    ? "border-sky-500/50 bg-sky-500/15 text-sky-300"
                    : "border-slate-800 bg-slate-900/60 text-slate-400 hover:text-slate-200"
                }`}
              >
                <Icon className="h-3.5 w-3.5" />
                <span>{tab.label}</span>
                {typeof tab.count === "number" && (
                  <span className="rounded bg-slate-950 px-1.5 py-0.5 font-mono text-[10px] text-slate-300">
                    {tab.count}
                  </span>
                )}
              </button>
            );
          })}
        </nav>

        {/* Tab Views */}
        {activeTab === "workers" && (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            <div className="lg:col-span-2 space-y-3">
              <div className="flex items-center justify-between">
                <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                  Worker Swarm ({activeWorkersCount} running / cap{" "}
                  {statusData?.max_concurrent_workers ?? 4})
                </h2>
              </div>

              {workers.length === 0 ? (
                <div className="rounded-xl border border-dashed border-slate-800 bg-slate-900/40 p-8 text-center text-sm text-slate-400">
                  No subtasks dispatched yet. Enter a plain-English goal above to launch the
                  Parallel Discovery Swarm.
                </div>
              ) : (
                <div className="space-y-2.5">
                  {workers.slice(0, 12).map((w) => (
                    <div
                      key={w.id}
                      className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span
                            className={`rounded border px-2 py-0.5 font-mono text-[10px] font-semibold ${
                              STATUS_CHIP[w.status] || STATUS_CHIP.PENDING
                            }`}
                          >
                            {w.status}
                          </span>
                          <span className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px] text-sky-300">
                            {w.worker_type}
                          </span>
                          {w.result?.strategy && (
                            <span className="rounded border border-sky-500/30 bg-sky-500/10 px-2 py-0.5 font-mono text-[10px] text-sky-300">
                              strategy: {w.result.strategy}
                            </span>
                          )}
                          {w.fallback_attempts > 0 && (
                            <span className="rounded border border-cyan-500/40 bg-cyan-500/10 px-2 py-0.5 font-mono text-[10px] text-cyan-300">
                              Adaptive Fallback ({w.fallback_attempts})
                            </span>
                          )}
                        </div>
                        <span className="font-mono text-[11px] text-slate-500">
                          {w.assigned_worker_id}
                        </span>
                      </div>

                      <div className="mt-2 text-sm font-medium text-slate-100">{w.title}</div>
                      {w.result?.output?.summary && (
                        <p className="mt-1.5 whitespace-pre-wrap text-xs text-slate-400 line-clamp-4">
                          {w.result.output.summary}
                        </p>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 space-y-3 h-fit">
              <div className="flex items-center justify-between">
                <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                  Supervisor Task Feed & Verifier
                </h2>
                {latestTask && (
                  <span
                    className={`rounded border px-2 py-0.5 font-mono text-[10px] font-semibold ${
                      STATUS_CHIP[latestTask.status] || STATUS_CHIP.PENDING
                    }`}
                  >
                    {latestTask.status}
                  </span>
                )}
              </div>

              {tasks.length === 0 ? (
                <p className="text-xs text-slate-500">Waiting for your first task...</p>
              ) : (
                <div className="space-y-3">
                  <div className="rounded-lg border border-slate-800 bg-slate-950 p-3">
                    <div className="text-[11px] text-slate-500">Latest Goal</div>
                    <div className="mt-1 text-xs font-medium text-slate-200">
                      {latestTask.goal}
                    </div>
                    {latestTask.summary?.verification && (
                      <div className="mt-2 flex items-center gap-2 font-mono text-[11px] text-emerald-300">
                        <ShieldCheck className="h-3.5 w-3.5" />
                        <span>
                          Verifier: {latestTask.summary.verification.status} (conf{" "}
                          {latestTask.summary.verification.confidence})
                        </span>
                      </div>
                    )}
                  </div>

                  <div className="max-h-80 overflow-y-auto rounded-lg border border-slate-800 bg-slate-950 p-3 font-mono text-[11px] leading-relaxed text-slate-300 whitespace-pre-wrap">
                    {latestTask.summary?.report_markdown || "Executing subtasks..."}
                  </div>

                  {latestTask.summary?.vault_export?.task_note && (
                    <div className="rounded border border-slate-800 bg-slate-950 px-2.5 py-1.5 font-mono text-[11px] text-amber-300">
                      Vault Export: {latestTask.summary.vault_export.task_note}
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        )}

        {activeTab === "chat" && (
          <AIChatPanel
            modelCatalog={modelCatalog}
            selectedChatModel={selectedChatModel}
            onChangeChatModel={setSelectedChatModel}
            onOpenModelHub={() => setActiveTab("models")}
            onStartOllama={handleStartOllama}
            startingOllama={startingOllama}
            onSendChat={handleSendChat}
          />
        )}

        {activeTab === "hitl" && (
          <HITLQueuePanel
            items={hitlItems}
            restorePoints={restorePoints}
            onApprove={handleApproveHitl}
            onReject={handleRejectHitl}
            onRollback={handleRollbackHitl}
            busyId={busyHitlId}
          />
        )}

        {activeTab === "models" && (
          <ModelHubPanel
            modelCatalog={modelCatalog}
            previewPlan={previewPlan}
            busyModel={busyModel}
            pullProgress={pullProgress}
            startingOllama={startingOllama}
            onStartOllama={handleStartOllama}
            onPreviewPlan={handlePreviewPlan}
            onAutoInstall={handleAutoInstallModels}
            onPullModel={handlePullModel}
            onSelectModels={handleSelectModels}
            onChatWithModel={handleChatWithModel}
          />
        )}

        {activeTab === "memory" && (
          <MemoryVaultPanel
            searchResults={kgSearchResults}
            kgOverview={kgOverview}
            playbooks={playbooks}
            vaultFiles={vaultFiles}
            onSearch={handleSearchMemory}
          />
        )}

        {activeTab === "watchers" && (
          <WatchersGovernorPanel
            governor={statusData?.governor}
            jobs={jobs}
            inboxItems={inboxItems}
            onUpdateGovernor={handleUpdateGovernor}
            onRunJob={handleRunJob}
            onToggleJob={handleToggleJob}
            onDropInboxSample={handleDropInboxSample}
            onScanInbox={handleScanInbox}
          />
        )}

        {activeTab === "graph" && (
          <LinkGraphCanvas graphs={graphs} onCrawl={handleCrawl} crawling={crawling} />
        )}

        {activeTab === "inspector" && (
          <SystemInspectorPanel
            data={systemData}
            loading={inspectorLoading}
            onRefresh={fetchSystemInspector}
            onStageMutation={handleStageMutation}
          />
        )}

        {activeTab === "logs" && <LiveLogsPanel logs={logs} />}
      </main>
    </div>
  );
}
