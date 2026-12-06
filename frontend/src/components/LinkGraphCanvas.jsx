import React, { useMemo, useState } from "react";
import { Globe, ZoomIn, ZoomOut, RotateCcw, ArrowUpRight, Network } from "lucide-react";

export default function LinkGraphCanvas({ graphs, onCrawl, crawling }) {
  const [selectedGraphId, setSelectedGraphId] = useState(null);
  const [selectedNodeId, setSelectedNodeId] = useState(null);
  const [zoom, setZoom] = useState(1);
  const [crawlUrl, setCrawlUrl] = useState("https://example.com");

  const activeGraph =
    (selectedGraphId ? graphs.find((g) => g.id === selectedGraphId) : null) ||
    graphs[0] ||
    null;

  const layout = useMemo(() => {
    if (!activeGraph || !activeGraph.nodes?.length) {
      return { positionedNodes: [], nodeLookup: {} };
    }
    const width = 760;
    const height = 420;
    const cx = width / 2;
    const cy = height / 2;

    const nodes = activeGraph.nodes;
    const seeds = nodes.filter((n) => n.node_type === "seed");
    const internals = nodes.filter((n) => n.node_type === "internal");
    const externals = nodes.filter((n) => n.node_type === "external");

    const positioned = [];
    const lookup = {};

    seeds.forEach((n, i) => {
      const p = { ...n, x: cx + i * 30, y: cy };
      positioned.push(p);
      lookup[n.id] = p;
    });

    internals.forEach((n, i) => {
      const angle = (2 * Math.PI * i) / Math.max(internals.length, 1) - Math.PI / 2;
      const r = 115;
      const p = {
        ...n,
        x: cx + r * Math.cos(angle),
        y: cy + r * Math.sin(angle),
      };
      positioned.push(p);
      lookup[n.id] = p;
    });

    externals.forEach((n, i) => {
      const angle = (2 * Math.PI * i) / Math.max(externals.length, 1) + 0.35;
      const rx = 270;
      const ry = 170;
      const p = {
        ...n,
        x: cx + rx * Math.cos(angle),
        y: cy + ry * Math.sin(angle),
      };
      positioned.push(p);
      lookup[n.id] = p;
    });

    return { positionedNodes: positioned, nodeLookup: lookup };
  }, [activeGraph]);

  const selectedNode = selectedNodeId ? layout.nodeLookup[selectedNodeId] : null;

  const handleSubmit = (e) => {
    e.preventDefault();
    if (crawlUrl.trim()) {
      onCrawl(crawlUrl.trim());
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/70 p-4">
        <form onSubmit={handleSubmit} className="flex flex-1 min-w-[260px] items-center gap-2">
          <Globe className="h-4 w-4 text-sky-400 shrink-0" />
          <input
            id="crawl-url-input"
            type="text"
            value={crawlUrl}
            onChange={(e) => setCrawlUrl(e.target.value)}
            placeholder="https://example.com"
            className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
          />
          <button
            id="crawl-domain-btn"
            type="submit"
            disabled={crawling}
            className="shrink-0 rounded-lg bg-sky-600 px-3.5 py-1.5 text-xs font-semibold text-white transition hover:bg-sky-500 disabled:opacity-50"
          >
            {crawling ? "Crawling (1 req/2s)..." : "Crawl Domain"}
          </button>
        </form>

        {graphs.length > 0 && (
          <div className="flex items-center gap-2">
            <select
              id="graph-selector"
              value={activeGraph?.id || ""}
              onChange={(e) => {
                setSelectedGraphId(e.target.value);
                setSelectedNodeId(null);
              }}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-200 focus:border-sky-500 focus:outline-none"
            >
              {graphs.map((g) => (
                <option key={g.id} value={g.id}>
                  {g.root_url} ({g.metrics?.total_nodes ?? g.nodes?.length ?? 0} nodes)
                </option>
              ))}
            </select>
            <button
              type="button"
              onClick={() => setZoom((z) => Math.min(1.8, Number((z + 0.15).toFixed(2))))}
              className="rounded-lg border border-slate-700 bg-slate-950 p-1.5 text-slate-300 hover:bg-slate-800"
              title="Zoom in"
            >
              <ZoomIn className="h-4 w-4" />
            </button>
            <button
              type="button"
              onClick={() => setZoom((z) => Math.max(0.6, Number((z - 0.15).toFixed(2))))}
              className="rounded-lg border border-slate-700 bg-slate-950 p-1.5 text-slate-300 hover:bg-slate-800"
              title="Zoom out"
            >
              <ZoomOut className="h-4 w-4" />
            </button>
            <button
              type="button"
              onClick={() => setZoom(1)}
              className="rounded-lg border border-slate-700 bg-slate-950 p-1.5 text-slate-300 hover:bg-slate-800"
              title="Reset zoom"
            >
              <RotateCcw className="h-4 w-4" />
            </button>
          </div>
        )}
      </div>

      {!activeGraph ? (
        <div className="flex h-80 flex-col items-center justify-center rounded-xl border border-dashed border-slate-800 bg-slate-900/40 text-center p-6">
          <Network className="mb-3 h-8 w-8 text-slate-500" />
          <p className="text-sm font-medium text-slate-300">No link topology mapped yet</p>
          <p className="mt-1 max-w-md text-xs text-slate-500">
            Submit a research/mapping task above or enter a domain URL to build an interactive
            inbound/outbound link graph respecting robots.txt and the 1 req/2s domain limit.
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
          <div className="lg:col-span-2 overflow-hidden rounded-xl border border-slate-800 bg-slate-950 p-3">
            <div className="mb-2 flex items-center justify-between text-xs text-slate-400">
              <div className="flex items-center gap-4">
                <span className="flex items-center gap-1.5">
                  <span className="h-2.5 w-2.5 rounded-full bg-sky-400" /> Seed Domain
                </span>
                <span className="flex items-center gap-1.5">
                  <span className="h-2.5 w-2.5 rounded-full bg-emerald-400" /> Internal Link
                </span>
                <span className="flex items-center gap-1.5">
                  <span className="h-2.5 w-2.5 rounded-full bg-amber-400" /> External Domain
                </span>
              </div>
              <span className="font-mono text-[11px] text-slate-500">
                {activeGraph.metrics?.fallback_used ? "Adaptive Fallback Topology" : "Live Crawl"}
              </span>
            </div>

            <svg
              viewBox="0 0 760 420"
              className="h-[380px] w-full rounded-lg bg-slate-900/40"
            >
              <defs>
                <marker
                  id="arrow-internal"
                  viewBox="0 0 10 10"
                  refX="20"
                  refY="5"
                  markerWidth="5"
                  markerHeight="5"
                  orient="auto-start-reverse"
                >
                  <path d="M 0 1 L 10 5 L 0 9 z" fill="#34d399" />
                </marker>
                <marker
                  id="arrow-external"
                  viewBox="0 0 10 10"
                  refX="20"
                  refY="5"
                  markerWidth="5"
                  markerHeight="5"
                  orient="auto-start-reverse"
                >
                  <path d="M 0 1 L 10 5 L 0 9 z" fill="#fbbf24" />
                </marker>
              </defs>

              <g transform={`translate(${380 * (1 - zoom)}, ${210 * (1 - zoom)}) scale(${zoom})`}>
                {activeGraph.edges?.map((edge, idx) => {
                  const s = layout.nodeLookup[edge.source];
                  const t = layout.nodeLookup[edge.target];
                  if (!s || !t) return null;
                  const isInternal = edge.relation === "internal";
                  return (
                    <line
                      key={`${edge.source}-${edge.target}-${idx}`}
                      x1={s.x}
                      y1={s.y}
                      x2={t.x}
                      y2={t.y}
                      stroke={isInternal ? "#10b981" : "#f59e0b"}
                      strokeOpacity={0.55}
                      strokeWidth={isInternal ? 1.8 : 1.4}
                      strokeDasharray={isInternal ? undefined : "4 3"}
                      markerEnd={isInternal ? "url(#arrow-internal)" : "url(#arrow-external)"}
                    />
                  );
                })}

                {layout.positionedNodes.map((node) => {
                  const isSelected = selectedNodeId === node.id;
                  const fill =
                    node.node_type === "seed"
                      ? "#38bdf8"
                      : node.node_type === "internal"
                      ? "#34d399"
                      : "#fbbf24";
                  const radius = node.node_type === "seed" ? 16 : 11;
                  return (
                    <g
                      key={node.id}
                      className="cursor-pointer"
                      onClick={() => setSelectedNodeId(node.id)}
                    >
                      <circle
                        cx={node.x}
                        cy={node.y}
                        r={isSelected ? radius + 4 : radius}
                        fill={fill}
                        fillOpacity={0.22}
                        stroke={fill}
                        strokeWidth={isSelected ? 2.8 : 1.8}
                      />
                      <circle cx={node.x} cy={node.y} r={4} fill={fill} />
                      <text
                        x={node.x}
                        y={node.y + radius + 13}
                        textAnchor="middle"
                        className="fill-slate-300 font-mono text-[10px]"
                      >
                        {node.label.length > 26 ? `${node.label.slice(0, 24)}..` : node.label}
                      </text>
                    </g>
                  );
                })}
              </g>
            </svg>
          </div>

          <div className="flex flex-col justify-between rounded-xl border border-slate-800 bg-slate-900/70 p-4 space-y-4">
            <div>
              <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                Graph Metrics
              </h3>
              <div className="mt-3 grid grid-cols-2 gap-2.5">
                <div className="rounded-lg border border-slate-800 bg-slate-950 p-2.5">
                  <div className="text-[11px] text-slate-400">Total Nodes</div>
                  <div className="mt-0.5 font-mono text-lg font-semibold text-slate-100">
                    {activeGraph.metrics?.total_nodes ?? 0}
                  </div>
                </div>
                <div className="rounded-lg border border-slate-800 bg-slate-950 p-2.5">
                  <div className="text-[11px] text-slate-400">Total Edges</div>
                  <div className="mt-0.5 font-mono text-lg font-semibold text-slate-100">
                    {activeGraph.metrics?.total_edges ?? 0}
                  </div>
                </div>
                <div className="rounded-lg border border-slate-800 bg-slate-950 p-2.5">
                  <div className="text-[11px] text-emerald-400">Internal Links</div>
                  <div className="mt-0.5 font-mono text-lg font-semibold text-emerald-300">
                    {activeGraph.metrics?.internal_links ?? 0}
                  </div>
                </div>
                <div className="rounded-lg border border-slate-800 bg-slate-950 p-2.5">
                  <div className="text-[11px] text-amber-400">External Links</div>
                  <div className="mt-0.5 font-mono text-lg font-semibold text-amber-300">
                    {activeGraph.metrics?.external_links ?? 0}
                  </div>
                </div>
              </div>
            </div>

            <div className="rounded-lg border border-slate-800 bg-slate-950 p-3">
              <div className="text-xs font-semibold text-slate-300">
                {selectedNode ? "Selected Node Telemetry" : "Click a node to inspect"}
              </div>
              {selectedNode ? (
                <div className="mt-2 space-y-1.5 text-xs">
                  <div className="font-mono text-sky-400 break-all">{selectedNode.url}</div>
                  <div className="flex items-center justify-between text-slate-400">
                    <span>Type: {selectedNode.node_type}</span>
                    <span>Domain: {selectedNode.domain}</span>
                  </div>
                  <div className="flex items-center justify-between font-mono text-slate-300">
                    <span>In-Degree: {selectedNode.in_degree}</span>
                    <span>Out-Degree: {selectedNode.out_degree}</span>
                  </div>
                  {/^https?:\/\//i.test(selectedNode.url || "") && (
                    <a
                      href={selectedNode.url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 pt-1 text-sky-400 hover:underline"
                    >
                      Open URL <ArrowUpRight className="h-3 w-3" />
                    </a>
                  )}
                </div>
              ) : (
                <p className="mt-1 text-xs text-slate-500">
                  Select any node in the topology SVG to view inbound/outbound degrees and canonical URL.
                </p>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
