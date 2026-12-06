import React, { useState } from "react";
import { Cpu, Download, HardDrive, Laptop, Monitor, CheckCircle2, Play, Sparkles } from "lucide-react";

const SIZE_BADGE = {
  small: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  medium: "border-sky-500/40 bg-sky-500/10 text-sky-300",
  large: "border-amber-500/40 bg-amber-500/10 text-amber-300",
  xl: "border-rose-500/40 bg-rose-500/10 text-rose-300",
};

export default function ModelHubPanel({
  modelCatalog,
  previewPlan,
  busyModel,
  onPreviewPlan,
  onAutoInstall,
  onPullModel,
  onSelectModels,
}) {
  const [selectedTier, setSelectedTier] = useState("auto");
  const [installMode, setInstallMode] = useState("pack");

  if (!modelCatalog) {
    return (
      <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-6 text-center text-sm text-slate-400">
        Detecting Windows 10/11 hardware and local Ollama models...
      </div>
    );
  }

  const {
    hardware,
    ollama,
    tiers,
    catalog,
    active_primary_model,
    active_fast_model,
    recommended_plan,
  } = modelCatalog;

  const FormIcon = hardware?.is_laptop ? Laptop : Monitor;
  const activePlan = previewPlan || recommended_plan;

  return (
    <div className="space-y-4">
      {/* Detected Hardware & OS Profile */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-lg border border-sky-500/40 bg-sky-500/10 text-sky-400">
              <FormIcon className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-slate-100">
                Hardware-Matched Multi-Size AI Model Provisioner
              </h2>
              <p className="text-xs text-slate-400">
                {hardware?.os_info?.display_os} · {hardware?.form_factor?.toUpperCase()} ·{" "}
                {hardware?.cpu_cores_logical} Threads · {hardware?.ram_total_gb} GB RAM ·{" "}
                {hardware?.gpu_name} ({hardware?.vram_total_gb} GB VRAM)
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 font-mono text-xs">
            <span
              className={`rounded border px-2.5 py-1 ${
                ollama?.running
                  ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                  : "border-amber-500/40 bg-amber-500/10 text-amber-300"
              }`}
            >
              Ollama: {ollama?.running ? "ONLINE" : "NOT RUNNING"}
            </span>
            <span className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-300">
              Recommended: {hardware?.recommended_tier}
            </span>
          </div>
        </div>

        {/* Active Models & Automated Tier Installer */}
        <div className="mt-4 grid grid-cols-1 gap-3 lg:grid-cols-3">
          <div className="rounded-lg border border-slate-800 bg-slate-950 p-3 space-y-1.5">
            <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
              Active Local Models (.env)
            </div>
            <div className="font-mono text-xs text-sky-300">
              Supervisor Primary: <span className="font-semibold">{active_primary_model}</span>
            </div>
            <div className="font-mono text-xs text-emerald-300">
              Fast Worker Model: <span className="font-semibold">{active_fast_model}</span>
            </div>
            <div className="flex items-center gap-1.5 pt-1 font-mono text-[11px] text-slate-400">
              <HardDrive className="h-3.5 w-3.5 text-amber-400" />
              <span>Free Disk: {hardware?.disk_free_gb} GB</span>
            </div>
          </div>

          <div className="lg:col-span-2 rounded-lg border border-slate-800 bg-slate-950 p-3 space-y-3">
            <div className="flex flex-wrap items-end gap-3">
              <div className="flex-1 min-w-[180px]">
                <label className="block text-[11px] text-slate-400 mb-1">
                  Hardware Tier / Model Size Pack
                </label>
                <select
                  id="model-tier-select"
                  value={selectedTier}
                  onChange={(e) => setSelectedTier(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
                >
                  <option value="auto">
                    Auto-Detect ({hardware?.recommended_tier})
                  </option>
                  {Object.entries(tiers || {}).map(([key, info]) => (
                    <option key={key} value={key}>
                      {key}: {info.label}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label className="block text-[11px] text-slate-400 mb-1">Install Mode</label>
                <select
                  id="model-mode-select"
                  value={installMode}
                  onChange={(e) => setInstallMode(e.target.value)}
                  className="rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
                >
                  <option value="pack">Multi-Size Pack (Primary + Fast)</option>
                  <option value="primary_only">Primary Only</option>
                </select>
              </div>

              <button
                id="preview-models-btn"
                type="button"
                disabled={Boolean(busyModel)}
                onClick={() => onPreviewPlan(selectedTier, installMode)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:bg-slate-800 disabled:opacity-50"
              >
                <Play className="h-3.5 w-3.5" />
                Preview Plan
              </button>

              <button
                id="auto-install-models-btn"
                type="button"
                disabled={Boolean(busyModel)}
                onClick={() => onAutoInstall(selectedTier, installMode, false)}
                className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-sky-500 disabled:opacity-50"
              >
                <Download className="h-3.5 w-3.5" />
                {busyModel === "__pack__" ? "Installing..." : "Auto-Install Models"}
              </button>
            </div>

            {activePlan && (
              <div
                id="model-plan-preview"
                className="flex flex-wrap items-center gap-2 rounded border border-slate-800 bg-slate-900/70 px-2.5 py-1.5 font-mono text-[11px] text-slate-300"
              >
                <Sparkles className="h-3.5 w-3.5 text-sky-400" />
                <span>
                  {previewPlan ? "Preview Plan" : "Auto Plan"} ({activePlan.resolved_tier} ·{" "}
                  {activePlan.mode}):
                </span>
                {activePlan.models_to_install?.map((m) => (
                  <span key={m} className="rounded bg-slate-800 px-1.5 py-0.5 text-sky-200">
                    {m}
                  </span>
                ))}
                <span className="text-slate-400">
                  (~{activePlan.total_download_gb} GB · Primary={activePlan.primary_model} · Fast=
                  {activePlan.fast_model})
                </span>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Multi-Size Model Catalog */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
        <div className="mb-3 flex items-center gap-2">
          <Cpu className="h-4 w-4 text-sky-400" />
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            Multi-Size Local Model Catalog ({catalog?.length || 0} Models: 1B–32B)
          </h3>
        </div>

        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {catalog?.map((item) => {
            const isPrimary = item.name === active_primary_model;
            const isFast = item.name === active_fast_model;
            return (
              <div
                key={item.name}
                className="rounded-lg border border-slate-800 bg-slate-950 p-3 flex flex-col justify-between gap-2"
              >
                <div>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-sm font-semibold text-slate-100">
                        {item.name}
                      </span>
                      <span
                        className={`rounded border px-1.5 py-0.5 font-mono text-[10px] uppercase ${
                          SIZE_BADGE[item.size_class] || SIZE_BADGE.small
                        }`}
                      >
                        {item.size_class} · {item.parameters}
                      </span>
                    </div>
                    <span className="font-mono text-[11px] text-slate-400">
                      {item.size_gb} GB · min {item.min_ram_gb}G RAM / {item.min_vram_gb}G VRAM
                    </span>
                  </div>

                  <p className="mt-1.5 text-xs text-slate-400">{item.description}</p>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                  <div className="flex items-center gap-1.5 font-mono text-[10px]">
                    <span
                      className={`rounded px-1.5 py-0.5 ${
                        item.fits_hardware
                          ? "bg-emerald-500/15 text-emerald-300"
                          : "bg-slate-800 text-slate-400"
                      }`}
                    >
                      {item.fits_hardware ? "FITS HARDWARE" : "EXCEEDS RAM/VRAM"}
                    </span>
                    {item.installed && (
                      <span className="inline-flex items-center gap-1 rounded bg-sky-500/15 px-1.5 py-0.5 text-sky-300">
                        <CheckCircle2 className="h-3 w-3" /> INSTALLED
                      </span>
                    )}
                    {isPrimary && (
                      <span className="rounded bg-sky-600/30 px-1.5 py-0.5 text-sky-200">
                        PRIMARY
                      </span>
                    )}
                    {isFast && (
                      <span className="rounded bg-emerald-600/30 px-1.5 py-0.5 text-emerald-200">
                        FAST WORKER
                      </span>
                    )}
                  </div>

                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      disabled={Boolean(busyModel)}
                      onClick={() => onPullModel(item.name)}
                      className="rounded border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] font-semibold text-slate-200 hover:bg-slate-800 disabled:opacity-50"
                    >
                      {busyModel === item.name ? "Pulling..." : "Pull"}
                    </button>
                    <button
                      type="button"
                      onClick={() => onSelectModels(item.name, active_fast_model)}
                      className="rounded border border-sky-500/40 bg-sky-500/10 px-2 py-1 text-[11px] font-semibold text-sky-300 hover:bg-sky-500/20"
                    >
                      Set Primary
                    </button>
                    <button
                      type="button"
                      onClick={() => onSelectModels(active_primary_model, item.name)}
                      className="rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-1 text-[11px] font-semibold text-emerald-300 hover:bg-emerald-500/20"
                    >
                      Set Fast
                    </button>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
