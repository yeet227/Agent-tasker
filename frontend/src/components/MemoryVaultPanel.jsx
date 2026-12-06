import React, { useState } from "react";
import { BookOpen, Search, FileText, Network, Sparkles } from "lucide-react";

export default function MemoryVaultPanel({
  searchResults,
  kgOverview,
  playbooks,
  vaultFiles,
  onSearch,
}) {
  const [query, setQuery] = useState("");
  const [selectedFilePath, setSelectedFilePath] = useState(null);

  const selectedFile =
    vaultFiles.find((f) => f.relative_path === selectedFilePath) || null;

  const handleSearch = (e) => {
    e.preventDefault();
    onSearch(query);
  };

  return (
    <div className="space-y-4">
      {/* Vector Knowledge Graph Semantic Query */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Network className="h-4 w-4 text-sky-400" />
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Persistent Vector Knowledge Graph ({kgOverview?.total_documents ?? 0} Docs ·{" "}
              {kgOverview?.total_relationships ?? 0} Links)
            </h2>
          </div>
          <span className="font-mono text-[11px] text-slate-500">
            sqlite-vector-256d · cross-session memory
          </span>
        </div>

        <form onSubmit={handleSearch} className="flex gap-2">
          <div className="relative flex-1">
            <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
            <input
              id="kg-search-input"
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Semantic query across extracted docs, Windows 10/11 drivers, MCP, and inbox logs..."
              className="w-full rounded-lg border border-slate-700 bg-slate-950 py-2 pl-9 pr-3 text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
            />
          </div>
          <button
            id="kg-search-btn"
            type="submit"
            className="rounded-lg bg-sky-600 px-4 py-2 text-xs font-semibold text-white hover:bg-sky-500"
          >
            Semantic Search
          </button>
        </form>

        {searchResults.length > 0 && (
          <div className="mt-3 space-y-2">
            {searchResults.map((hit) => (
              <div
                key={hit.doc_id}
                className="rounded-lg border border-slate-800 bg-slate-950 p-3"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-slate-100">{hit.title}</span>
                  <div className="flex items-center gap-2 font-mono text-[10px]">
                    <span className="rounded bg-sky-500/15 px-1.5 py-0.5 text-sky-300">
                      sim {hit.score.toFixed(3)}
                    </span>
                    <span className="rounded bg-slate-800 px-1.5 py-0.5 text-slate-300">
                      {hit.strategy}
                    </span>
                  </div>
                </div>
                <div className="mt-1 font-mono text-[11px] text-sky-400 truncate">
                  {hit.source_url}
                </div>
                <p className="mt-1.5 text-xs text-slate-400 line-clamp-2">{hit.excerpt}</p>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Playbooks & Markdown Vault */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="mb-3 flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-emerald-400" />
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Episodic Playbook Memory ({playbooks.length})
            </h3>
          </div>
          {playbooks.length === 0 ? (
            <p className="text-xs text-slate-500">
              Proven workarounds from adaptive fallbacks are automatically saved here as reusable
              JSON & Markdown playbooks.
            </p>
          ) : (
            <div className="space-y-2.5 max-h-80 overflow-y-auto pr-1">
              {playbooks.map((pb) => (
                <div key={pb.id} className="rounded-lg border border-slate-800 bg-slate-950 p-3">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-slate-100">{pb.title}</span>
                    <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 font-mono text-[10px] text-emerald-300">
                      used {pb.success_count}x
                    </span>
                  </div>
                  <div className="mt-1 font-mono text-[11px] text-slate-400">
                    Trigger: {pb.trigger_pattern}
                  </div>
                  <ul className="mt-2 list-disc space-y-1 pl-4 text-xs text-slate-300">
                    {pb.workaround_steps?.map((step, i) => (
                      <li key={i}>{step}</li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <div className="mb-3 flex items-center gap-2">
            <BookOpen className="h-4 w-4 text-amber-400" />
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Obsidian / VS Code Markdown Vault ({vaultFiles.length} Notes)
            </h3>
          </div>
          {vaultFiles.length === 0 ? (
            <p className="text-xs text-slate-500">
              Completed research briefs and inbox summaries export to <code>./vault/</code> with{" "}
              <code>[[wiki-style]]</code> backlinks.
            </p>
          ) : (
            <div className="space-y-2 max-h-80 overflow-y-auto pr-1">
              {vaultFiles.map((vf) => (
                <button
                  key={vf.relative_path}
                  type="button"
                  onClick={() => setSelectedFilePath(vf.relative_path)}
                  className={`w-full text-left rounded-lg border p-2.5 transition ${
                    selectedFile?.relative_path === vf.relative_path
                      ? "border-sky-500/50 bg-sky-500/10"
                      : "border-slate-800 bg-slate-950 hover:border-slate-700"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1.5 font-mono text-xs text-slate-100">
                      <FileText className="h-3.5 w-3.5 text-sky-400" />
                      {vf.relative_path}
                    </span>
                    <span className="font-mono text-[10px] text-slate-500">
                      {vf.backlinks?.length || 0} backlinks
                    </span>
                  </div>
                  {vf.backlinks?.length > 0 && (
                    <div className="mt-1.5 flex flex-wrap gap-1">
                      {vf.backlinks.slice(0, 5).map((bl) => (
                        <span
                          key={bl}
                          className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-amber-300"
                        >
                          [[{bl}]]
                        </span>
                      ))}
                    </div>
                  )}
                </button>
              ))}
            </div>
          )}

          {selectedFile && (
            <div className="mt-3 rounded-lg border border-slate-800 bg-slate-950 p-3">
              <div className="mb-1 font-mono text-[11px] text-sky-400">
                {selectedFile.relative_path}
              </div>
              <pre className="max-h-40 overflow-y-auto whitespace-pre-wrap font-mono text-[11px] text-slate-300">
                {selectedFile.preview}
              </pre>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
