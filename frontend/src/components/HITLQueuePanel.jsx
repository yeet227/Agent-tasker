import React from "react";
import { ShieldAlert, CheckCircle2, XCircle, Terminal, Lock, RotateCcw, ShieldCheck } from "lucide-react";

const RISK_STYLES = {
  HIGH: "border-rose-500/40 bg-rose-500/10 text-rose-300",
  MEDIUM: "border-amber-500/40 bg-amber-500/10 text-amber-300",
  LOW: "border-sky-500/40 bg-sky-500/10 text-sky-300",
};

const STATUS_BADGE = {
  PENDING_APPROVAL: "bg-amber-500/15 text-amber-300 border-amber-500/40",
  APPROVED: "bg-emerald-500/15 text-emerald-300 border-emerald-500/40",
  REJECTED: "bg-rose-500/15 text-rose-300 border-rose-500/40",
  FAILED: "bg-rose-500/15 text-rose-300 border-rose-500/40",
};

export default function HITLQueuePanel({
  items,
  restorePoints = [],
  onApprove,
  onReject,
  onRollback,
  busyId,
}) {
  const pending = items.filter((i) => i.status === "PENDING_APPROVAL");
  const resolved = items.filter((i) => i.status !== "PENDING_APPROVAL");
  const rpById = Object.fromEntries(restorePoints.map((r) => [r.id, r]));

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between rounded-xl border border-amber-500/30 bg-amber-950/20 px-4 py-3">
        <div className="flex items-center gap-3">
          <Lock className="h-5 w-5 text-amber-400 shrink-0" />
          <div>
            <h2 className="text-sm font-semibold text-slate-100">
              Human-in-the-Loop (HITL) Execution Gate & Pre-Flight Restore Points
            </h2>
            <p className="text-xs text-slate-400">
              All <code className="font-mono text-amber-300">SYSTEM_MUTATION</code> tools pause here.
              Approving automatically creates a native OS pre-flight restore point and attaches a one-click rollback.
            </p>
          </div>
        </div>
        <span className="rounded-md border border-amber-500/40 bg-amber-500/15 px-2.5 py-1 font-mono text-xs font-semibold text-amber-300">
          {pending.length} Pending
        </span>
      </div>

      {items.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-800 bg-slate-900/40 p-8 text-center">
          <ShieldAlert className="mx-auto mb-2 h-7 w-7 text-slate-500" />
          <p className="text-sm text-slate-300">Approval queue is currently empty</p>
          <p className="mt-1 text-xs text-slate-500">
            Stage a Windows 10/11 winget, Chocolatey, or PnP driver update from the System Inspector
            or ask the Supervisor to update packages or drivers.
          </p>
        </div>
      ) : (
        <div className="space-y-3">
          {[...pending, ...resolved].map((item) => {
            const isPending = item.status === "PENDING_APPROVAL";
            const isBusy = busyId === item.id;
            const rp = item.restore_point_id ? rpById[item.restore_point_id] : null;
            return (
              <div
                key={item.id}
                data-testid={`hitl-card-${item.id}`}
                className={`rounded-xl border p-4 transition ${
                  isPending
                    ? "border-amber-500/40 bg-slate-900/90"
                    : "border-slate-800 bg-slate-900/50 opacity-90"
                }`}
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span
                      className={`rounded border px-2 py-0.5 font-mono text-[11px] font-semibold ${
                        STATUS_BADGE[item.status] || STATUS_BADGE.PENDING_APPROVAL
                      }`}
                    >
                      {item.status}
                    </span>
                    <span
                      className={`rounded border px-2 py-0.5 font-mono text-[11px] ${
                        RISK_STYLES[item.risk_level] || RISK_STYLES.MEDIUM
                      }`}
                    >
                      RISK: {item.risk_level}
                    </span>
                    {item.signature_verified ? (
                      <span className="inline-flex items-center gap-1 rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-0.5 font-mono text-[11px] text-emerald-300">
                        <ShieldCheck className="h-3 w-3" />
                        SIG VERIFIED ({item.publisher_signature})
                      </span>
                    ) : (item.publisher_signature || item.sha256_checksum) ? (
                      <span className="inline-flex items-center gap-1 rounded border border-rose-500/40 bg-rose-500/10 px-2 py-0.5 font-mono text-[11px] text-rose-300">
                        <ShieldAlert className="h-3 w-3" />
                        UNVERIFIED SIGNATURE ({item.publisher_signature || "Unsigned"})
                      </span>
                    ) : null}
                    <span className="font-mono text-xs text-slate-400">{item.tool_name}</span>
                  </div>
                  <span className="font-mono text-[11px] text-slate-500">{item.worker_id}</span>
                </div>

                <p className="mt-2 text-xs text-slate-300">{item.risk_summary}</p>
                {item.sha256_checksum && (
                  <div className="mt-1 font-mono text-[11px] text-slate-400">
                    SHA-256: <span className="text-sky-300">{item.sha256_checksum}</span>
                  </div>
                )}

                <div className="mt-3 rounded-lg border border-slate-800 bg-slate-950 p-3">
                  <div className="mb-1 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                    <Terminal className="h-3.5 w-3.5 text-sky-400" />
                    Exact Command To Execute
                  </div>
                  <code className="block overflow-x-auto font-mono text-xs text-sky-300">
                    {item.exact_command}
                  </code>
                </div>

                {item.execution_output && (
                  <div className="mt-2.5 rounded-lg border border-slate-800 bg-slate-950/80 px-3 py-2 font-mono text-xs text-slate-300">
                    {item.execution_output}
                  </div>
                )}

                {item.rollback_command && (
                  <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950 px-3 py-2">
                    <div className="text-[11px] font-mono text-slate-400">
                      <span className="text-amber-300 font-semibold">
                        Restore Point [{item.restore_point_id?.slice(0, 8)}] ({rp?.status || "CREATED"}):
                      </span>{" "}
                      <span className="text-slate-300">{item.rollback_command}</span>
                    </div>
                    {rp?.status !== "ROLLED_BACK" && onRollback && (
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => onRollback(item.id)}
                        className="inline-flex items-center gap-1 rounded border border-amber-500/40 bg-amber-500/15 px-2.5 py-1 text-[11px] font-semibold text-amber-300 hover:bg-amber-500/25 disabled:opacity-50"
                      >
                        <RotateCcw className="h-3 w-3" />
                        One-Click Rollback
                      </button>
                    )}
                  </div>
                )}

                {isPending && (
                  <div className="mt-3 flex items-center justify-end gap-2">
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => onReject(item.id)}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs font-semibold text-rose-300 transition hover:bg-rose-500/20 disabled:opacity-50"
                    >
                      <XCircle className="h-3.5 w-3.5" />
                      Reject
                    </button>
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => onApprove(item.id)}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3.5 py-1.5 text-xs font-semibold text-white transition hover:bg-emerald-500 disabled:opacity-50"
                    >
                      <CheckCircle2 className="h-3.5 w-3.5" />
                      {isBusy ? "Processing..." : "Create Restore Point & Execute"}
                    </button>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
