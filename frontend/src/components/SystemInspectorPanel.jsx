import React from "react";
import { Cpu, HardDrive, RefreshCw, Package, Wrench, ShieldCheck } from "lucide-react";

export default function SystemInspectorPanel({ data, loading, onRefresh, onStageMutation }) {
  if (!data) {
    return (
      <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-6 text-center text-sm text-slate-400">
        Loading Windows 10/11 & host telemetry...
      </div>
    );
  }

  const { health, packages, drivers } = data;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/70 p-4">
        <div>
          <h2 className="text-sm font-semibold text-slate-100">
            Local System & Driver Inspector ({health.display_os})
          </h2>
          <p className="mt-0.5 text-xs text-slate-400">
            Read-only OS telemetry (<code>psutil</code>, <code>{packages.native_manager}</code>,{" "}
            <code>pnputil</code>) for {health.os_edition || "Windows 10/11"}. Staging any upgrade
            routes strictly through the HITL approval queue.
          </p>
          {packages.winget_install_hint && (
            <p className="mt-1 text-xs text-amber-300">{packages.winget_install_hint}</p>
          )}
        </div>
        <button
          id="refresh-inspector-btn"
          type="button"
          onClick={onRefresh}
          disabled={loading}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:bg-slate-800 disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
          Re-scan System
        </button>
      </div>

      {/* Telemetry Cards */}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>CPU Utilization ({health.cpu_cores_logical} Threads)</span>
            <Cpu className="h-4 w-4 text-sky-400" />
          </div>
          <div className="mt-2 font-mono text-2xl font-semibold text-slate-100">
            {health.cpu_percent}%
          </div>
          <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
            <div
              className="h-full bg-sky-400"
              style={{ width: `${Math.min(100, health.cpu_percent)}%` }}
            />
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>
              Memory ({health.memory_used_gb} / {health.memory_total_gb} GB)
            </span>
            <ShieldCheck className="h-4 w-4 text-emerald-400" />
          </div>
          <div className="mt-2 font-mono text-2xl font-semibold text-slate-100">
            {health.memory_percent}%
          </div>
          <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
            <div
              className="h-full bg-emerald-400"
              style={{ width: `${Math.min(100, health.memory_percent)}%` }}
            />
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>
              Disk ({health.disk_used_gb} / {health.disk_total_gb} GB)
            </span>
            <HardDrive className="h-4 w-4 text-amber-400" />
          </div>
          <div className="mt-2 font-mono text-2xl font-semibold text-slate-100">
            {health.disk_percent}%
          </div>
          <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-800">
            <div
              className="h-full bg-amber-400"
              style={{ width: `${Math.min(100, health.disk_percent)}%` }}
            />
          </div>
        </div>
      </div>

      {/* Packages & Drivers */}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="mb-3 flex items-center gap-2">
            <Package className="h-4 w-4 text-sky-400" />
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Outdated Packages ({packages.packages?.length || 0})
            </h3>
          </div>
          <div className="space-y-2.5">
            {packages.packages?.map((pkg, idx) => (
              <div
                key={`${pkg.source || "pkg"}-${pkg.package_id}-${idx}`}
                className="rounded-lg border border-slate-800 bg-slate-950 p-3"
              >
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <div className="text-xs font-semibold text-slate-100">{pkg.name}</div>
                    <div className="font-mono text-[11px] text-slate-400">
                      {pkg.package_id} · {pkg.installed_version} →{" "}
                      <span className="text-emerald-400">{pkg.available_version}</span>
                    </div>
                  </div>
                  <button
                    type="button"
                    onClick={() =>
                      onStageMutation("stage_package_update", {
                        package_id: pkg.package_id,
                        version: pkg.available_version,
                        source: pkg.source,
                        exact_command: pkg.suggested_command,
                        risk_summary: `Upgrade ${pkg.name} (${pkg.installed_version} -> ${pkg.available_version}) via ${pkg.source}.`,
                      })
                    }
                    className="shrink-0 rounded-md border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 text-[11px] font-semibold text-amber-300 hover:bg-amber-500/20"
                  >
                    Stage HITL Update
                  </button>
                </div>
                <code className="mt-2 block truncate font-mono text-[11px] text-slate-500">
                  {pkg.suggested_command}
                </code>
              </div>
            ))}
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="mb-3 flex items-center gap-2">
            <Wrench className="h-4 w-4 text-amber-400" />
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Windows 10/11 PnP Drivers ({drivers.drivers?.length || 0})
            </h3>
          </div>
          <div className="space-y-2.5">
            {drivers.drivers?.map((drv, idx) => (
              <div
                key={`${drv.device_name}-${drv.inf_name}-${idx}`}
                className="rounded-lg border border-slate-800 bg-slate-950 p-3"
              >
                <div className="flex items-center justify-between gap-2">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="text-xs font-semibold text-slate-100">
                        {drv.device_name}
                      </span>
                      <span
                        className={`rounded px-1.5 py-0.5 font-mono text-[10px] ${
                          drv.status === "OUTDATED" || drv.status === "UNSIGNED"
                            ? "bg-amber-500/15 text-amber-300"
                            : "bg-emerald-500/15 text-emerald-300"
                        }`}
                      >
                        {drv.status}
                      </span>
                    </div>
                    <div className="font-mono text-[11px] text-slate-400">
                      {drv.inf_name} · v{drv.installed_version} → {drv.latest_version}
                    </div>
                  </div>
                  {drv.suggested_command && (
                    <button
                      type="button"
                      onClick={() =>
                        onStageMutation("stage_driver_update", {
                          device_name: drv.device_name,
                          inf_path: drv.inf_name,
                          publisher: drv.provider,
                          exact_command: drv.suggested_command,
                          risk_summary: `Install updated signed driver for ${drv.device_name} (${drv.installed_version} -> ${drv.latest_version}).`,
                        })
                      }
                      className="shrink-0 rounded-md border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 text-[11px] font-semibold text-amber-300 hover:bg-amber-500/20"
                    >
                      Stage HITL Driver
                    </button>
                  )}
                </div>
                {drv.suggested_command && (
                  <code className="mt-2 block truncate font-mono text-[11px] text-slate-500">
                    {drv.suggested_command}
                  </code>
                )}
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
