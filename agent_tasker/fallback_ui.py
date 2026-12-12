"""Zero-dependency built-in HTML/JS Web Console served when frontend/dist is absent."""

from __future__ import annotations

_FALLBACK_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Agent-Tasker — Local Multi-Agent & AI Console</title>
  <style>
    :root {
      --bg: #090d16;
      --surface: #0f172a;
      --surface-alt: #020617;
      --border: #1e293b;
      --text: #e2e8f0;
      --muted: #94a3b8;
      --sky: #38bdf8;
      --sky-btn: #0284c7;
      --emerald: #34d399;
      --amber: #fbbf24;
      --rose: #fb7185;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }
    code, pre, .mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
    header {
      position: sticky; top: 0; z-index: 10;
      background: rgba(11, 16, 27, 0.96);
      border-bottom: 1px solid var(--border);
      padding: 12px 20px;
    }
    .wrap { max-width: 1180px; margin: 0 auto; }
    .row { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
    .between { justify-content: space-between; }
    .pill {
      display: inline-flex; align-items: center; gap: 6px;
      padding: 4px 10px; border-radius: 6px; font-size: 12px;
      background: var(--surface); border: 1px solid var(--border); color: var(--text);
    }
    .pill.ok { border-color: rgba(52, 211, 153, 0.45); color: var(--emerald); }
    .pill.warn { border-color: rgba(251, 191, 36, 0.45); color: var(--amber); }
    .pill.err { border-color: rgba(251, 113, 133, 0.45); color: var(--rose); }
    main { max-width: 1180px; margin: 0 auto; padding: 18px 20px 40px; }
    .card {
      background: var(--surface); border: 1px solid var(--border);
      border-radius: 10px; padding: 16px; margin-bottom: 14px;
    }
    .tabs { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }
    button {
      cursor: pointer; border-radius: 7px; font-size: 12px; font-weight: 600;
      padding: 7px 13px; border: 1px solid var(--border);
      background: var(--surface); color: var(--text);
    }
    button:hover { border-color: var(--sky); }
    button:disabled { opacity: 0.5; cursor: not-allowed; }
    button.primary { background: var(--sky-btn); border-color: var(--sky-btn); color: #fff; }
    button.tab.active { background: rgba(56, 189, 248, 0.16); border-color: var(--sky); color: var(--sky); }
    input[type="text"], textarea, select {
      background: var(--surface-alt); color: var(--text);
      border: 1px solid #334155; border-radius: 7px; padding: 9px 12px; font-size: 13px;
    }
    input[type="text"]:focus, textarea:focus, select:focus { outline: none; border-color: var(--sky); }
    .banner {
      padding: 10px 14px; border-radius: 8px; margin-bottom: 14px; font-size: 13px;
      border: 1px solid var(--border); background: var(--surface); display: none;
    }
    .banner.show { display: block; }
    .banner.ok { border-color: rgba(52, 211, 153, 0.5); color: var(--emerald); }
    .banner.warn { border-color: rgba(251, 191, 36, 0.5); color: var(--amber); }
    .banner.err { border-color: rgba(251, 113, 133, 0.5); color: var(--rose); }
    .chat-box {
      height: 360px; overflow-y: auto; background: var(--surface-alt);
      border: 1px solid var(--border); border-radius: 8px; padding: 12px; margin-bottom: 10px;
    }
    .msg {
      padding: 9px 12px; border-radius: 8px; margin-bottom: 10px; max-width: 88%;
      white-space: pre-wrap; font-size: 13px;
    }
    .msg.user { margin-left: auto; background: rgba(2, 132, 199, 0.25); border: 1px solid rgba(56, 189, 248, 0.4); }
    .msg.assistant { background: #111827; border: 1px solid var(--border); }
    .msg.error { background: rgba(251, 113, 133, 0.12); border: 1px solid rgba(251, 113, 133, 0.4); color: #fecdd3; }
    .msg-meta { font-size: 11px; color: var(--muted); margin-bottom: 4px; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(290px, 1fr)); gap: 12px; }
    .progress-track {
      width: 100%; height: 10px; background: var(--surface-alt); border-radius: 999px;
      border: 1px solid var(--border); overflow: hidden; margin-top: 8px;
    }
    .progress-fill { height: 100%; background: var(--sky); width: 0%; transition: width 0.25s ease; }
    .hidden { display: none !important; }
    .small { font-size: 12px; color: var(--muted); }
    pre.report {
      background: var(--surface-alt); border: 1px solid var(--border); border-radius: 8px;
      padding: 12px; white-space: pre-wrap; max-height: 320px; overflow-y: auto; font-size: 12px;
    }
  </style>
</head>
<body>
  <header>
    <div class="wrap row between">
      <div>
        <div class="row">
          <strong style="font-size:16px;">Agent-Tasker</strong>
          <span class="pill mono">v2.1 · Built-in Console</span>
        </div>
        <div class="small">Local-first Windows 10 &amp; 11 Multi-Agent &amp; Ollama AI Workspace</div>
      </div>
      <div class="row">
        <span id="hdr-llm" class="pill mono">LLM: checking...</span>
        <span id="hdr-ollama" class="pill mono">Ollama: checking...</span>
        <span id="hdr-hitl" class="pill mono">HITL: 0</span>
      </div>
    </div>
  </header>

  <main>
    <div id="banner" class="banner"></div>

    <div class="tabs">
      <button class="tab active" data-tab="chat">AI Assistant Chat</button>
      <button class="tab" data-tab="models">Local AI Models</button>
      <button class="tab" data-tab="tasks">Supervisor Swarm Tasks</button>
      <button class="tab" data-tab="hitl">HITL Queue &amp; Logs</button>
    </div>

    <!-- AI Chat Tab -->
    <section id="panel-chat" class="card">
      <div class="row between" style="margin-bottom:10px;">
        <div>
          <strong>Chat Directly with Your Local AI Model</strong>
          <div class="small">Uses local Ollama (or fallback installed model) with optional Knowledge Graph grounding.</div>
        </div>
        <div class="row">
          <select id="chat-model-select" class="mono">
            <option value="">Auto (Active Model)</option>
          </select>
          <label class="small row" style="gap:5px;">
            <input type="checkbox" id="chat-kg-check" checked /> Use Knowledge Graph
          </label>
          <button id="chat-clear-btn" type="button">Clear</button>
        </div>
      </div>

      <div id="chat-ollama-alert" class="card hidden" style="background:var(--surface-alt);padding:10px;margin-bottom:10px;">
        <div class="row between">
          <span id="chat-ollama-msg" class="small"></span>
          <div class="row">
            <button type="button" id="chat-start-ollama-btn" class="primary">Start Local Ollama</button>
            <button type="button" id="chat-goto-models-btn">Open Model Installer</button>
          </div>
        </div>
      </div>

      <div id="chat-history" class="chat-box">
        <div class="small">Ask a question or give a prompt below to chat with your downloaded local AI model.</div>
      </div>

      <form id="chat-form" class="row">
        <input id="chat-input" type="text" style="flex:1;min-width:220px;" placeholder="Ask your local AI model anything..." />
        <button id="chat-send-btn" type="submit" class="primary">Send</button>
      </form>
    </section>

    <!-- Local AI Models Tab -->
    <section id="panel-models" class="card hidden">
      <div class="row between" style="margin-bottom:12px;">
        <div>
          <strong>Local AI Model Provisioner (Ollama)</strong>
          <div id="hw-line" class="small mono">Detecting hardware...</div>
        </div>
        <div class="row">
          <button type="button" id="btn-start-ollama" class="primary">Start Local Ollama</button>
          <button type="button" id="btn-refresh-models">Refresh Status</button>
        </div>
      </div>

      <div class="card" style="background:var(--surface-alt);">
        <div class="row">
          <select id="tier-select" class="mono">
            <option value="auto">Auto-Detect Tier</option>
            <option value="ultra_light">ultra_light (1.5B + 1B)</option>
            <option value="laptop">laptop (3B + 1.5B + Phi3)</option>
            <option value="desktop">desktop (8B + 3B + 7B)</option>
            <option value="workstation">workstation (14B + 8B + 3B)</option>
            <option value="enthusiast">enthusiast (32B + 14B + 8B)</option>
            <option value="all_sizes">all_sizes (Multi-Size Pack)</option>
          </select>
          <select id="mode-select" class="mono">
            <option value="pack">Multi-Size Pack</option>
            <option value="primary_only">Primary Only</option>
          </select>
          <button type="button" id="btn-auto-install" class="primary">Auto-Install Models</button>
        </div>
        <div id="pull-progress-box" class="hidden" style="margin-top:12px;">
          <div class="row between small mono">
            <span id="pull-label">Downloading...</span>
            <span id="pull-pct">0%</span>
          </div>
          <div class="progress-track"><div id="pull-bar" class="progress-fill"></div></div>
        </div>
      </div>

      <div id="model-catalog-grid" class="grid"></div>
    </section>

    <!-- Supervisor Tasks Tab -->
    <section id="panel-tasks" class="card hidden">
      <form id="task-form" class="row" style="margin-bottom:12px;">
        <input id="task-input" type="text" style="flex:1;min-width:240px;" placeholder="Enter a multi-step goal for the Supervisor-Worker Swarm..." />
        <button id="task-submit-btn" type="submit" class="primary">Dispatch Supervisor</button>
      </form>
      <div id="task-report-container" class="small">No tasks executed yet.</div>
    </section>

    <!-- HITL & Logs Tab -->
    <section id="panel-hitl" class="card hidden">
      <strong>HITL Approval Queue</strong>
      <div id="hitl-list" style="margin:10px 0 18px;" class="small">Loading...</div>
      <strong>Recent System &amp; Download Logs</strong>
      <pre id="logs-box" class="report" style="margin-top:8px;">Loading logs...</pre>
    </section>
  </main>

  <script>
    (function () {
      const state = {
        tab: "chat",
        messages: [],
        catalogData: null,
        statusData: null,
        pullProgress: null,
        sendingChat: false
      };

      const el = (id) => document.getElementById(id);

      function showBanner(kind, text) {
        const b = el("banner");
        b.className = "banner show " + (kind || "ok");
        b.textContent = text;
      }

      async function apiJson(url, opts) {
        const res = await fetch(url, opts || {});
        let body = null;
        try { body = await res.json(); } catch (_) {}
        if (!res.ok) {
          throw new Error((body && (body.detail || body.message || body.error)) || ("HTTP " + res.status));
        }
        return body;
      }

      function switchTab(tab) {
        state.tab = tab;
        document.querySelectorAll("button.tab").forEach((btn) => {
          btn.classList.toggle("active", btn.dataset.tab === tab);
        });
        ["chat", "models", "tasks", "hitl"].forEach((name) => {
          el("panel-" + name).classList.toggle("hidden", name !== tab);
        });
      }

      document.querySelectorAll("button.tab").forEach((btn) => {
        btn.addEventListener("click", () => switchTab(btn.dataset.tab));
      });

      function renderChatMessages() {
        const box = el("chat-history");
        box.innerHTML = "";
        if (state.messages.length === 0) {
          const empty = document.createElement("div");
          empty.className = "small";
          empty.textContent = "Ask a question or give a prompt below to chat with your downloaded local AI model.";
          box.appendChild(empty);
          return;
        }
        for (const m of state.messages) {
          const item = document.createElement("div");
          item.className = "msg " + m.role + (m.isError ? " error" : "");
          const meta = document.createElement("div");
          meta.className = "msg-meta mono";
          meta.textContent = m.meta || (m.role === "user" ? "You" : "AI Assistant");
          const body = document.createElement("div");
          body.textContent = m.content;
          item.appendChild(meta);
          item.appendChild(body);
          box.appendChild(item);
        }
        box.scrollTop = box.scrollHeight;
      }

      function renderModelsAndStatus() {
        const s = state.statusData;
        const c = state.catalogData;
        if (s && s.llm) {
          el("hdr-llm").textContent = "LLM: " + s.llm.provider + " (" + s.llm.model + ")";
          el("hdr-hitl").textContent = "HITL: " + (s.pending_hitl_count || 0);
        }
        if (c) {
          const running = Boolean(c.ollama && c.ollama.running);
          const installed = (c.ollama && c.ollama.installed_models) || [];
          const olPill = el("hdr-ollama");
          olPill.textContent = running ? ("Ollama: ONLINE (" + installed.length + " model" + (installed.length === 1 ? "" : "s") + ")") : "Ollama: OFFLINE";
          olPill.className = "pill mono " + (running ? "ok" : "warn");

          const chatAlert = el("chat-ollama-alert");
          if (!running || installed.length === 0) {
            chatAlert.classList.remove("hidden");
            el("chat-ollama-msg").textContent = !running
              ? "Local Ollama is not running yet. Click 'Start Local Ollama' or open Model Installer."
              : "Ollama is running, but 0 models are installed yet. Open Model Installer to pull a model.";
          } else {
            chatAlert.classList.add("hidden");
          }

          const sel = el("chat-model-select");
          const currentVal = sel.value;
          sel.innerHTML = "";
          const defOpt = document.createElement("option");
          defOpt.value = "";
          defOpt.textContent = "Auto (" + (c.active_primary_model || "active") + ")";
          sel.appendChild(defOpt);
          for (const m of installed) {
            const opt = document.createElement("option");
            opt.value = m;
            opt.textContent = m;
            sel.appendChild(opt);
          }
          if (currentVal && installed.includes(currentVal)) sel.value = currentVal;

          const hw = c.hardware || {};
          el("hw-line").textContent =
            (hw.os_info ? hw.os_info.display_os : "OS") + " | " +
            (hw.cpu_cores_logical || "?") + " Threads | " +
            (hw.ram_total_gb || "?") + " GB RAM | " +
            (hw.gpu_name || "GPU") + " (" + (hw.vram_total_gb || 0) + " GB VRAM) | Tier: " +
            (hw.recommended_tier || "auto");

          const grid = el("model-catalog-grid");
          grid.innerHTML = "";
          const allItems = [...(c.catalog || [])];
          for (const cm of (c.custom_installed_models || [])) {
            allItems.push({
              name: cm,
              size_class: "custom",
              parameters: "local",
              size_gb: "?",
              description: "Custom installed Ollama model detected on disk.",
              installed: true,
              fits_hardware: true
            });
          }
          for (const item of allItems) {
            const card = document.createElement("div");
            card.className = "card";
            card.style.marginBottom = "0";
            card.style.background = "var(--surface-alt)";

            const title = document.createElement("div");
            title.className = "row between";
            const nameEl = document.createElement("strong");
            nameEl.className = "mono";
            nameEl.textContent = item.name;
            const statusSpan = document.createElement("span");
            statusSpan.className = "pill mono " + (item.installed ? "ok" : "");
            statusSpan.textContent = item.installed ? "INSTALLED" : (item.size_gb + " GB");
            title.appendChild(nameEl);
            title.appendChild(statusSpan);

            const desc = document.createElement("div");
            desc.className = "small";
            desc.style.margin = "8px 0 10px";
            desc.textContent = item.description || "";

            const actions = document.createElement("div");
            actions.className = "row";

            const pullBtn = document.createElement("button");
            pullBtn.type = "button";
            pullBtn.textContent = item.installed ? "Re-Pull" : "Pull";
            pullBtn.addEventListener("click", () => startPullModel(item.name));
            actions.appendChild(pullBtn);

            const primBtn = document.createElement("button");
            primBtn.type = "button";
            primBtn.textContent = item.name === c.active_primary_model ? "Primary (Active)" : "Set Primary";
            primBtn.addEventListener("click", () => selectModels(item.name, c.active_fast_model));
            actions.appendChild(primBtn);

            if (item.installed) {
              const chatBtn = document.createElement("button");
              chatBtn.type = "button";
              chatBtn.className = "primary";
              chatBtn.textContent = "Chat";
              chatBtn.addEventListener("click", () => {
                const chatSel = el("chat-model-select");
                const hasOpt = Array.from(chatSel.options).some((o) => o.value === item.name);
                if (!hasOpt) {
                  const extra = document.createElement("option");
                  extra.value = item.name;
                  extra.textContent = item.name;
                  chatSel.appendChild(extra);
                }
                chatSel.value = item.name;
                switchTab("chat");
              });
              actions.appendChild(chatBtn);
            }

            card.appendChild(title);
            card.appendChild(desc);
            card.appendChild(actions);
            grid.appendChild(card);
          }
        }
      }

      function renderPullProgress() {
        const p = state.pullProgress;
        const box = el("pull-progress-box");
        if (!p || (!p.active && !p.error && p.status === "idle")) {
          box.classList.add("hidden");
          return;
        }
        box.classList.remove("hidden");
        const step = p.pack_total > 1 ? ("[" + p.pack_index + "/" + p.pack_total + "] ") : "";
        const sizeInfo = p.total_mb > 0 ? (" (" + p.completed_mb + " / " + p.total_mb + " MB)") : "";
        el("pull-label").textContent = p.error
          ? ("Error: " + p.error)
          : (step + (p.model || "model") + " - " + (p.status || "pulling") + sizeInfo);
        const pct = Number(p.percent || 0);
        el("pull-pct").textContent = pct.toFixed(1) + "%";
        el("pull-bar").style.width = Math.max(0, Math.min(100, pct)) + "%";
      }

      async function startPullModel(modelName) {
        showBanner("warn", "Starting download for " + modelName + "...");
        try {
          const res = await apiJson("/api/models/pull", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ model_name: modelName, dry_run: false, background: true })
          });
          state.pullProgress = (res && res.progress) || { active: true, model: modelName, status: "starting", percent: 0 };
          renderPullProgress();
          await refreshPullStatus();
        } catch (err) {
          showBanner("err", "Failed to start pull: " + err.message);
        }
      }

      async function selectModels(primary, fast) {
        try {
          await apiJson("/api/models/select", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ primary_model: primary, fast_model: fast, update_env: true })
          });
          showBanner("ok", "Selected primary model: " + primary);
          await refreshAll();
        } catch (err) {
          showBanner("err", "Model selection failed: " + err.message);
        }
      }

      async function refreshPullStatus() {
        try {
          const prevActive = state.pullProgress && state.pullProgress.active;
          state.pullProgress = await apiJson("/api/models/pull-status");
          renderPullProgress();
          if (state.pullProgress && !state.pullProgress.active && state.pullProgress.error && prevActive) {
            showBanner("err", "Model download error: " + state.pullProgress.error);
            await refreshAll();
          } else if (prevActive && !state.pullProgress.active) {
            showBanner("ok", "Model download completed! Your local model is ready to chat.");
            await refreshAll();
          }
        } catch (_) {}
      }

      async function refreshAll() {
        const results = await Promise.allSettled([
          apiJson("/api/status"),
          apiJson("/api/models/catalog"),
          apiJson("/api/models/pull-status"),
          apiJson("/api/tasks"),
          apiJson("/api/hitl"),
          apiJson("/api/logs?limit=40")
        ]);
        if (results[0].status === "fulfilled") state.statusData = results[0].value;
        else showBanner("err", "Cannot reach Agent-Tasker backend API (/api/status). Ensure server is running.");

        if (results[1].status === "fulfilled") state.catalogData = results[1].value;
        if (results[2].status === "fulfilled") state.pullProgress = results[2].value;

        if (results[3].status === "fulfilled") {
          const tasks = results[3].value || [];
          const container = el("task-report-container");
          if (tasks.length === 0) {
            container.textContent = "No tasks executed yet.";
          } else {
            const latest = tasks[0];
            container.innerHTML = "";
            const header = document.createElement("div");
            header.className = "mono small";
            header.style.marginBottom = "8px";
            header.textContent = "Latest Task [" + latest.status + "]: " + latest.goal;
            const pre = document.createElement("pre");
            pre.className = "report";
            pre.textContent = (latest.summary && latest.summary.report_markdown) || "Executing...";
            container.appendChild(header);
            container.appendChild(pre);
          }
        }

        if (results[4].status === "fulfilled") {
          const items = results[4].value || [];
          const hitlBox = el("hitl-list");
          hitlBox.innerHTML = "";
          if (items.length === 0) {
            hitlBox.textContent = "No HITL mutation requests pending or recorded.";
          } else {
            for (const item of items.slice(0, 10)) {
              const row = document.createElement("div");
              row.className = "card";
              row.style.background = "var(--surface-alt)";
              row.style.padding = "10px";
              const lbl = document.createElement("div");
              lbl.className = "mono small";
              lbl.textContent = "[" + item.status + "] " + item.exact_command;
              row.appendChild(lbl);
              if (item.status === "PENDING_APPROVAL") {
                const btns = document.createElement("div");
                btns.className = "row";
                btns.style.marginTop = "8px";
                const appBtn = document.createElement("button");
                appBtn.className = "primary";
                appBtn.textContent = "Approve & Create Restore Point";
                appBtn.addEventListener("click", async () => {
                  try {
                    await apiJson("/api/hitl/" + item.id + "/approve", { method: "POST" });
                    showBanner("ok", "Approved HITL mutation with Pre-Flight Restore Point.");
                    await refreshAll();
                  } catch (err) {
                    showBanner("err", "Approve failed: " + err.message);
                  }
                });
                const rejBtn = document.createElement("button");
                rejBtn.textContent = "Reject";
                rejBtn.addEventListener("click", async () => {
                  try {
                    await apiJson("/api/hitl/" + item.id + "/reject", {
                      method: "POST",
                      headers: { "Content-Type": "application/json" },
                      body: JSON.stringify({ reason: "Rejected from built-in console" })
                    });
                    showBanner("warn", "Rejected HITL mutation.");
                    await refreshAll();
                  } catch (err) {
                    showBanner("err", "Reject failed: " + err.message);
                  }
                });
                btns.appendChild(appBtn);
                btns.appendChild(rejBtn);
                row.appendChild(btns);
              }
              hitlBox.appendChild(row);
            }
          }
        }

        if (results[5].status === "fulfilled") {
          const logs = results[5].value || [];
          el("logs-box").textContent = logs
            .map((l) => "[" + (l.timestamp || "") + "] [" + l.level + "] " + l.event_type + ": " + l.message)
            .join("\\n");
        }

        renderModelsAndStatus();
        renderPullProgress();
      }

      el("chat-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const input = el("chat-input");
        const text = input.value.trim();
        if (!text || state.sendingChat) return;
        state.sendingChat = true;
        el("chat-send-btn").disabled = true;
        const historyPayload = state.messages
          .filter((m) => !m.isError)
          .map((m) => ({ role: m.role, content: m.content }));
        state.messages.push({ role: "user", content: text, meta: "You" });
        input.value = "";
        renderChatMessages();

        try {
          const res = await apiJson("/api/chat", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              message: text,
              history: historyPayload,
              model: el("chat-model-select").value || null,
              use_knowledge_graph: el("chat-kg-check").checked
            })
          });
          if (res.ok) {
            const note = res.fallback_model_used ? " (fallback)" : "";
            state.messages.push({
              role: "assistant",
              content: res.reply,
              meta: res.provider + " · " + res.model + note
            });
          } else {
            state.messages.push({
              role: "assistant",
              content: res.error || "Unable to get a response from the AI model.",
              meta: "Model Notice",
              isError: true
            });
          }
        } catch (err) {
          state.messages.push({
            role: "assistant",
            content: "Chat request failed: " + err.message,
            meta: "Error",
            isError: true
          });
        } finally {
          state.sendingChat = false;
          el("chat-send-btn").disabled = false;
          renderChatMessages();
        }
      });

      el("chat-clear-btn").addEventListener("click", () => {
        state.messages = [];
        renderChatMessages();
      });

      async function startOllamaAction() {
        showBanner("warn", "Starting local Ollama daemon...");
        try {
          const res = await apiJson("/api/models/start-ollama", { method: "POST" });
          if (res.running) {
            showBanner("ok", "Ollama is online at " + res.base_url);
          } else if (!res.binary_found) {
            showBanner("err", "Ollama is not installed yet. Run install_models.ps1 or install from https://ollama.com/download");
          } else {
            showBanner("warn", "Could not confirm Ollama startup on port 11434 yet.");
          }
          await refreshAll();
        } catch (err) {
          showBanner("err", "Failed to start Ollama: " + err.message);
        }
      }

      el("btn-start-ollama").addEventListener("click", startOllamaAction);
      el("chat-start-ollama-btn").addEventListener("click", startOllamaAction);
      el("chat-goto-models-btn").addEventListener("click", () => switchTab("models"));
      el("btn-refresh-models").addEventListener("click", refreshAll);

      el("btn-auto-install").addEventListener("click", async () => {
        showBanner("warn", "Starting automated hardware-matched model pack download...");
        try {
          const res = await apiJson("/api/models/auto-install", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              tier: el("tier-select").value,
              mode: el("mode-select").value,
              dry_run: false,
              update_env: true,
              background: true
            })
          });
          state.pullProgress = (res && res.progress) || { active: true, mode: "pack", status: "starting", percent: 0 };
          renderPullProgress();
          await refreshPullStatus();
        } catch (err) {
          showBanner("err", "Auto-install failed to start: " + err.message);
        }
      });

      el("task-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const input = el("task-input");
        const goal = input.value.trim();
        if (!goal) return;
        const btn = el("task-submit-btn");
        btn.disabled = true;
        btn.textContent = "Swarming...";
        try {
          await apiJson("/api/tasks", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ goal, wait_for_completion: true })
          });
          input.value = "";
          showBanner("ok", "Supervisor task completed.");
          await refreshAll();
        } catch (err) {
          showBanner("err", "Task failed: " + err.message);
        } finally {
          btn.disabled = false;
          btn.textContent = "Dispatch Supervisor";
        }
      });

      refreshAll();
      setInterval(() => {
        if (state.pullProgress && state.pullProgress.active) refreshPullStatus();
        else refreshAll();
      }, 2500);
    })();
  </script>
</body>
</html>
"""


def render_fallback_dashboard_html() -> str:
    """Return a complete self-contained fallback HTML console when frontend/dist is unavailable."""
    return _FALLBACK_HTML
