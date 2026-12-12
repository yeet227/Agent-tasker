import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App.jsx";
import "./index.css";

class DashboardErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, errorMessage: "" };
  }

  static getDerivedStateFromError(error) {
    return {
      hasError: true,
      errorMessage: error?.message || String(error || "Unexpected render error"),
    };
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="min-h-screen bg-[#090d16] text-slate-100 flex items-center justify-center p-6">
          <div className="max-w-lg w-full rounded-xl border border-rose-500/40 bg-slate-900 p-6 space-y-4">
            <h1 className="text-base font-bold text-rose-300">
              Agent-Tasker UI encountered a rendering error
            </h1>
            <p className="text-xs font-mono text-slate-300 break-words bg-slate-950 p-3 rounded border border-slate-800">
              {this.state.errorMessage}
            </p>
            <div className="flex flex-wrap items-center gap-3">
              <button
                type="button"
                onClick={() => window.location.reload()}
                className="rounded-lg bg-sky-600 px-4 py-2 text-xs font-semibold text-white hover:bg-sky-500"
              >
                Reload Console
              </button>
              <a
                href="/api/status"
                className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs font-mono text-sky-300 hover:border-sky-500"
              >
                Inspect /api/status
              </a>
            </div>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <DashboardErrorBoundary>
      <App />
    </DashboardErrorBoundary>
  </React.StrictMode>
);
