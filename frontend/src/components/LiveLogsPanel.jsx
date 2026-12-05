import React, { useState } from "react";
import { ScrollText } from "lucide-react";

const EVENT_COLORS = {
  HITL_GATE_TRIGGERED: "text-amber-300 bg-amber-500/10 border-amber-500/30",
  HITL_APPROVED: "text-emerald-300 bg-emerald-500/10 border-emerald-500/30",
  HITL_REJECTED: "text-rose-300 bg-rose-500/10 border-rose-500/30",
  ETHICAL_GUARDRAIL_BLOCK: "text-rose-300 bg-rose-500/15 border-rose-500/40",
  FALLBACK_TRIGGERED: "text-cyan-300 bg-cyan-500/10 border-cyan-500/30",
  RATE_LIMIT_WAIT: "text-sky-300 bg-sky-500/10 border-sky-500/30",
  HTTP_BACKOFF_RETRY: "text-amber-300 bg-amber-500/10 border-amber-500/30",
  ROBOTS_TXT_BLOCK: "text-rose-300 bg-rose-500/10 border-rose-500/30",
};

export default function LiveLogsPanel({ logs }) {
  const [filterEvent, setFilterEvent] = useState("ALL");

  const visibleLogs =
    filterEvent === "ALL" ? logs : logs.filter((l) => l.event_type === filterEvent);

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <ScrollText className="h-4 w-4 text-sky-400" />
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            Live Guardrail & Execution Telemetry ({visibleLogs.length})
          </h3>
        </div>
        <select
          value={filterEvent}
          onChange={(e) => setFilterEvent(e.target.value)}
          className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 font-mono text-xs text-slate-200 focus:border-sky-500 focus:outline-none"
        >
          <option value="ALL">All Events</option>
          <option value="RATE_LIMIT_WAIT">RATE_LIMIT_WAIT</option>
          <option value="FALLBACK_TRIGGERED">FALLBACK_TRIGGERED</option>
          <option value="HITL_GATE_TRIGGERED">HITL_GATE_TRIGGERED</option>
          <option value="ETHICAL_GUARDRAIL_BLOCK">ETHICAL_GUARDRAIL_BLOCK</option>
          <option value="WORKER_STARTED">WORKER_STARTED</option>
          <option value="WORKER_COMPLETED">WORKER_COMPLETED</option>
        </select>
      </div>

      <div className="max-h-[430px] space-y-1.5 overflow-y-auto pr-1 font-mono text-xs">
        {visibleLogs.length === 0 ? (
          <div className="py-10 text-center text-slate-500">No log entries matching filter.</div>
        ) : (
          visibleLogs.map((log) => (
            <div
              key={log.id}
              className="flex flex-wrap items-start gap-2 rounded-lg border border-slate-800/80 bg-slate-950/80 px-3 py-2"
            >
              <span className="shrink-0 text-[11px] text-slate-500">
                {new Date(log.timestamp).toLocaleTimeString()}
              </span>
              <span
                className={`shrink-0 rounded border px-1.5 py-0.5 text-[10px] font-semibold ${
                  EVENT_COLORS[log.event_type] ||
                  "text-slate-300 bg-slate-800/60 border-slate-700"
                }`}
              >
                {log.event_type}
              </span>
              {log.worker_id && (
                <span className="shrink-0 text-[11px] text-sky-400">[{log.worker_id}]</span>
              )}
              <span className="flex-1 text-slate-200 break-words">{log.message}</span>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
