import React, { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Bot,
  BookOpen,
  Cpu,
  MessageSquare,
  Play,
  Send,
  Sparkles,
  Trash2,
} from "lucide-react";

export default function AIChatPanel({
  modelCatalog,
  selectedChatModel,
  onChangeChatModel,
  onOpenModelHub,
  onStartOllama,
  startingOllama,
  onSendChat,
}) {
  const [messages, setMessages] = useState([]);
  const [prompt, setPrompt] = useState("");
  const [useKg, setUseKg] = useState(true);
  const [sending, setSending] = useState(false);
  const endRef = useRef(null);

  const ollama = modelCatalog?.ollama;
  const installedModels = ollama?.installed_models || [];
  const ollamaRunning = Boolean(ollama?.running);
  const activePrimary = modelCatalog?.active_primary_model || "llama3.1:8b";

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, sending]);

  const handleSubmit = async (e) => {
    e.preventDefault();
    const text = prompt.trim();
    if (!text || sending) return;

    const history = messages
      .filter((m) => !m.isError)
      .map((m) => ({ role: m.role, content: m.content }));

    setMessages((prev) => [...prev, { role: "user", content: text, meta: "You" }]);
    setPrompt("");
    setSending(true);

    try {
      const res = await onSendChat({
        message: text,
        history,
        model: selectedChatModel || null,
        use_knowledge_graph: useKg,
      });
      if (res.ok) {
        setMessages((prev) => [
          ...prev,
          {
            role: "assistant",
            content: res.reply,
            meta: `${res.provider} · ${res.model}${
              res.fallback_model_used ? " (auto-fallback)" : ""
            }${res.kg_context_used > 0 ? ` · ${res.kg_context_used} KG doc(s)` : ""}`,
          },
        ]);
      } else {
        setMessages((prev) => [
          ...prev,
          {
            role: "assistant",
            content: res.error || "Local model did not return a response.",
            meta: "Model Notice",
            isError: true,
          },
        ]);
      }
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: `Chat request failed: ${err.message}`,
          meta: "Error",
          isError: true,
        },
      ]);
    } finally {
      setSending(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-lg border border-sky-500/40 bg-sky-500/10 text-sky-400">
              <MessageSquare className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-slate-100">
                Direct Local AI Assistant Chat
              </h2>
              <p className="text-xs text-slate-400">
                Converse directly with your downloaded Ollama models (100% local &amp; private) with optional Knowledge Graph grounding.
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <div className="flex items-center gap-1.5">
              <Cpu className="h-3.5 w-3.5 text-sky-400" />
              <select
                id="ai-chat-model-select"
                value={selectedChatModel}
                onChange={(e) => onChangeChatModel(e.target.value)}
                className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
              >
                <option value="">Auto ({activePrimary})</option>
                {selectedChatModel && !installedModels.includes(selectedChatModel) && (
                  <option value={selectedChatModel}>{selectedChatModel}</option>
                )}
                {installedModels.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            </div>

            <label className="inline-flex items-center gap-1.5 rounded-lg border border-slate-800 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-300 cursor-pointer">
              <input
                id="ai-chat-kg-toggle"
                type="checkbox"
                checked={useKg}
                onChange={(e) => setUseKg(e.target.checked)}
                className="accent-sky-500"
              />
              <BookOpen className="h-3.5 w-3.5 text-emerald-400" />
              <span>Ground with KG</span>
            </label>

            <button
              type="button"
              onClick={() => setMessages([])}
              disabled={messages.length === 0}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-300 hover:bg-slate-800 disabled:opacity-40"
            >
              <Trash2 className="h-3.5 w-3.5" />
              Clear
            </button>
          </div>
        </div>

        {(!ollamaRunning || installedModels.length === 0) && (
          <div className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3.5 py-2.5 text-xs text-amber-200">
            <div className="flex items-center gap-2">
              <AlertTriangle className="h-4 w-4 shrink-0 text-amber-300" />
              <span>
                {!ollamaRunning
                  ? "Local Ollama daemon is currently OFFLINE. Start Ollama or open Local AI Models to pull your models."
                  : "Ollama is running, but no models are installed locally yet. Pull a model in Local AI Models first."}
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {!ollamaRunning && ollama?.binary_found && (
                <button
                  id="chat-start-ollama-btn"
                  type="button"
                  disabled={startingOllama}
                  onClick={onStartOllama}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-amber-500 disabled:opacity-50"
                >
                  <Play className="h-3.5 w-3.5" />
                  {startingOllama ? "Starting..." : "Start Local Ollama"}
                </button>
              )}
              <button
                type="button"
                onClick={onOpenModelHub}
                className="inline-flex items-center gap-1.5 rounded-lg border border-sky-500/40 bg-sky-500/15 px-3 py-1.5 text-xs font-semibold text-sky-200 hover:bg-sky-500/25"
              >
                <Sparkles className="h-3.5 w-3.5" />
                Open Local AI Models
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Chat Conversation Feed */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 space-y-3">
        <div
          id="ai-chat-transcript"
          className="h-96 overflow-y-auto rounded-lg border border-slate-800 bg-slate-950 p-4 space-y-3"
        >
          {messages.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center text-center text-xs text-slate-500 space-y-2">
              <Bot className="h-8 w-8 text-sky-500/50" />
              <p>
                Send a prompt below to chat directly with your downloaded local AI model (or switch to Swarm &amp; Reports for multi-worker web/OS automation).
              </p>
            </div>
          ) : (
            messages.map((m, idx) => (
              <div
                key={idx}
                className={`rounded-lg border px-3.5 py-2.5 text-xs leading-relaxed max-w-[88%] ${
                  m.role === "user"
                    ? "ml-auto border-sky-500/40 bg-sky-500/15 text-slate-100"
                    : m.isError
                    ? "border-rose-500/40 bg-rose-500/10 text-rose-200"
                    : "border-slate-800 bg-slate-900 text-slate-200"
                }`}
              >
                <div className="mb-1 font-mono text-[10px] text-slate-400">{m.meta}</div>
                <div className="whitespace-pre-wrap">{m.content}</div>
              </div>
            ))
          )}
          {sending && (
            <div className="rounded-lg border border-slate-800 bg-slate-900 px-3.5 py-2 text-xs text-sky-300 font-mono max-w-[60%]">
              Thinking locally with {selectedChatModel || activePrimary}...
            </div>
          )}
          <div ref={endRef} />
        </div>

        <form onSubmit={handleSubmit} className="flex flex-col gap-2 sm:flex-row">
          <input
            id="ai-chat-input"
            type="text"
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            placeholder="Ask your local AI model anything..."
            className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3.5 py-2.5 text-sm text-slate-100 placeholder:text-slate-500 focus:border-sky-500 focus:outline-none"
          />
          <button
            id="ai-chat-send-btn"
            type="submit"
            disabled={sending || !prompt.trim()}
            className="inline-flex items-center justify-center gap-2 rounded-lg bg-sky-600 px-5 py-2.5 text-sm font-semibold text-white transition hover:bg-sky-500 disabled:opacity-50"
          >
            <Send className="h-4 w-4" />
            {sending ? "Sending..." : "Send"}
          </button>
        </form>
      </div>
    </div>
  );
}
