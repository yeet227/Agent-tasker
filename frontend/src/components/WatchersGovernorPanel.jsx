import React, { useEffect, useState } from "react";
import { Clock, FolderInput, Gauge, Play, Shield, UploadCloud } from "lucide-react";

export default function WatchersGovernorPanel({
  governor,
  jobs,
  inboxItems,
  onUpdateGovernor,
  onRunJob,
  onToggleJob,
  onDropInboxSample,
  onScanInbox,
}) {
  const [maxWorkers, setMaxWorkers] = useState(governor?.max_concurrent_workers ?? 4);
  const [maxRam, setMaxRam] = useState(governor?.max_ram_usage_percent ?? 85);
  const [maxVram, setMaxVram] = useState(governor?.max_vram_usage_percent ?? 85);
  const [tokenBudget, setTokenBudget] = useState(governor?.per_task_token_budget ?? 16000);
  const [sampleName, setSampleName] = useState("win11-driver-install.log");
  const [sampleText, setSampleText] = useState(
    "[2026-12-05] INFO Starting pnputil driver audit\n[2026-12-05] WARN Intel Wi-Fi 6E AX211 driver 23.40.0.4 is outdated\n[2026-12-05] INFO Staged update via HITL queue"
  );

  useEffect(() => {
    if (!governor) return;
    setMaxWorkers(governor.max_concurrent_workers ?? 4);
    setMaxRam(governor.max_ram_usage_percent ?? 85);
    setMaxVram(governor.max_vram_usage_percent ?? 85);
    setTokenBudget(governor.per_task_token_budget ?? 16000);
  }, [
    governor?.max_concurrent_workers,
    governor?.max_ram_usage_percent,
    governor?.max_vram_usage_percent,
    governor?.per_task_token_budget,
  ]);

  const handleSaveGovernor = (e) => {
    e.preventDefault();
    onUpdateGovernor({
      max_concurrent_workers: Number(maxWorkers),
      max_ram_usage_percent: Number(maxRam),
      max_vram_usage_percent: Number(maxVram),
      per_task_token_budget: Number(tokenBudget),
    });
  };

  return (
    <div className="space-y-4">
      {/* Swarm Resource & Secret Governor */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Gauge className="h-4 w-4 text-sky-400" />
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Swarm Resource & Secret Credential Governor
            </h2>
          </div>
          <span className="inline-flex items-center gap-1.5 rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-0.5 font-mono text-[11px] text-emerald-300">
            <Shield className="h-3 w-3" />
            Secret Proxy Active · {governor?.credential_proxy_blocks ?? 0} Blocked
          </span>
        </div>

        <form onSubmit={handleSaveGovernor} className="grid grid-cols-2 gap-3 sm:grid-cols-5 items-end">
          <div>
            <label className="block text-[11px] text-slate-400 mb-1">Max Workers</label>
            <input
              type="number"
              min={1}
              max={32}
              value={maxWorkers}
              onChange={(e) => setMaxWorkers(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
            />
          </div>
          <div>
            <label className="block text-[11px] text-slate-400 mb-1">
              RAM Cap % (Now: {governor?.current_ram_percent ?? 0}%)
            </label>
            <input
              type="number"
              min={10}
              max={99}
              value={maxRam}
              onChange={(e) => setMaxRam(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
            />
          </div>
          <div>
            <label className="block text-[11px] text-slate-400 mb-1">
              VRAM Cap % (Now: {governor?.current_vram_percent ?? 0}%)
            </label>
            <input
              type="number"
              min={10}
              max={99}
              value={maxVram}
              onChange={(e) => setMaxVram(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
            />
          </div>
          <div>
            <label className="block text-[11px] text-slate-400 mb-1">Task Token Budget</label>
            <input
              type="number"
              min={500}
              max={500000}
              step={500}
              value={tokenBudget}
              onChange={(e) => setTokenBudget(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
            />
          </div>
          <button
            id="save-governor-btn"
            type="submit"
            className="rounded-lg bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-sky-500 h-[34px]"
          >
            Apply Governor Caps
          </button>
        </form>
      </div>

      {/* Scheduler + Watched Inbox */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 space-y-3">
          <div className="flex items-center gap-2">
            <Clock className="h-4 w-4 text-sky-400" />
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Background Scheduler Daemon ({jobs.length} Jobs)
            </h3>
          </div>
          <div className="space-y-2.5">
            {jobs.map((job) => (
              <div key={job.id} className="rounded-lg border border-slate-800 bg-slate-950 p-3">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="text-xs font-semibold text-slate-100">{job.name}</div>
                    <div className="mt-0.5 font-mono text-[11px] text-slate-400">
                      {job.cron_description} · Runs: {job.run_count}
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => onToggleJob(job.id, !job.enabled)}
                      className={`rounded border px-2 py-1 font-mono text-[10px] ${
                        job.enabled
                          ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                          : "border-slate-700 bg-slate-900 text-slate-400"
                      }`}
                    >
                      {job.enabled ? "ENABLED" : "PAUSED"}
                    </button>
                    <button
                      type="button"
                      onClick={() => onRunJob(job.id)}
                      className="inline-flex items-center gap-1 rounded bg-sky-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-sky-500"
                    >
                      <Play className="h-3 w-3" />
                      Run Now
                    </button>
                  </div>
                </div>
                <p className="mt-1.5 text-xs text-slate-400">{job.goal}</p>
              </div>
            ))}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <FolderInput className="h-4 w-4 text-amber-400" />
              <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
                Watched <code>inbox/</code> Auto-Organizer ({inboxItems.length})
              </h3>
            </div>
            <button
              type="button"
              onClick={onScanInbox}
              className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-[11px] font-semibold text-slate-200 hover:bg-slate-800"
            >
              Scan Inbox
            </button>
          </div>

          <div className="rounded-lg border border-slate-800 bg-slate-950 p-3 space-y-2">
            <div className="flex gap-2">
              <input
                type="text"
                value={sampleName}
                onChange={(e) => setSampleName(e.target.value)}
                className="flex-1 rounded border border-slate-700 bg-slate-900 px-2.5 py-1 font-mono text-xs text-slate-100"
              />
              <button
                id="drop-inbox-btn"
                type="button"
                onClick={() => onDropInboxSample(sampleName, sampleText)}
                className="inline-flex items-center gap-1 rounded bg-amber-600 px-3 py-1 text-xs font-semibold text-white hover:bg-amber-500"
              >
                <UploadCloud className="h-3.5 w-3.5" />
                Drop & Auto-Organize
              </button>
            </div>
            <textarea
              rows={2}
              value={sampleText}
              onChange={(e) => setSampleText(e.target.value)}
              className="w-full rounded border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-[11px] text-slate-300"
            />
          </div>

          <div className="space-y-2 max-h-56 overflow-y-auto pr-1">
            {inboxItems.map((item) => (
              <div key={item.id} className="rounded-lg border border-slate-800 bg-slate-950 p-2.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-xs text-slate-100">
                    {item.original_filename}
                  </span>
                  <span className="rounded bg-amber-500/15 px-1.5 py-0.5 font-mono text-[10px] text-amber-300">
                    {item.category}
                  </span>
                </div>
                <div className="mt-1 font-mono text-[10px] text-emerald-400 truncate">
                  → {item.organized_path}
                </div>
                <p className="mt-1 text-xs text-slate-400 line-clamp-2">{item.summary_excerpt}</p>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
