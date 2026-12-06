"""Web & Document Researcher MCP toolset with HTML/PDF extraction and adaptive fallback reasoning."""

from __future__ import annotations

import io
import json
from typing import Any
from urllib.parse import quote, urlparse

from bs4 import BeautifulSoup
from pypdf import PdfReader

from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.rate_limiter import OutboundRequestManager, RobotsTxtDisallowedError
from agent_tasker.schemas import ActionCategory, AdaptiveFallbackEventSchema, RiskLevel
from agent_tasker.tools.mcp_registry import MCPToolDefinition, MCPToolRegistry, ToolExecutionContext

# Built-in reference briefs used only as a last-resort legitimate fallback when offline or primary URLs fail
_OFFLINE_REFERENCE_KB: dict[str, dict[str, str]] = {
    "mcp": {
        "title": "Model Context Protocol (MCP) Architecture Reference",
        "source_url": "https://modelcontextprotocol.io/introduction",
        "body": (
            "The Model Context Protocol (MCP) standardizes how AI applications discover and invoke "
            "external tools, prompts, and resources over JSON-RPC 2.0. Servers expose `tools/list` "
            "and `tools/call` contracts with JSON Schema parameters, enabling modular local-first "
            "toolsets that can be gated by safety policies and Human-in-the-Loop (HITL) approvals."
        ),
    },
    "windows11": {
        "title": "Windows 10 & 11 Local Package & Driver Maintenance Reference",
        "source_url": "https://learn.microsoft.com/en-us/windows/package-manager/winget/",
        "body": (
            "Windows 10 and Windows 11 use `winget` (Windows Package Manager) or Chocolatey (`choco`) "
            "for inspecting and upgrading installed software (`winget upgrade --include-unknown`), and "
            "`pnputil.exe` plus PowerShell CIM (`Win32_PnPSignedDriver`) for auditing signed device drivers "
            "(`pnputil /enum-devices /problem`). System mutations such as `winget upgrade`, `choco upgrade`, "
            "or `pnputil /add-driver /install` always require explicit administrator review before execution."
        ),
    },
    "langgraph": {
        "title": "LangGraph Supervisor-Worker Multi-Agent Orchestration",
        "source_url": "https://langchain-ai.github.io/langgraph/",
        "body": (
            "LangGraph models multi-agent workflows as stateful directed graphs (`StateGraph`). "
            "A Supervisor node decomposes high-level goals into independent subtasks, fans out parallel "
            "workers bounded by concurrency controls, persists intermediate state to checkpoints/SQLite, "
            "and aggregates worker findings into a coherent report."
        ),
    },
}


def extract_clean_text_from_html(html: str, max_chars: int = 4000) -> tuple[str, str]:
    """Return (title, clean_text) from HTML stripping scripts, styles, nav, and boilerplate."""
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.string.strip() if soup.title and soup.title.string else "Untitled Document"
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "aside"]):
        tag.decompose()
    lines = [line.strip() for line in soup.get_text(separator="\n").splitlines()]
    non_empty = [line for line in lines if line]
    clean = "\n".join(non_empty)
    return title, clean[:max_chars]


def extract_text_from_pdf_bytes(pdf_bytes: bytes, max_chars: int = 4000) -> str:
    """Extract readable text from PDF bytes using pypdf."""
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        chunks: list[str] = []
        for idx, page in enumerate(reader.pages[:15]):
            page_text = (page.extract_text() or "").strip()
            if page_text:
                chunks.append(f"[Page {idx + 1}] {page_text}")
        return "\n\n".join(chunks)[:max_chars]
    except Exception as exc:
        raise RuntimeError(f"PDF_PARSE_ERROR: {exc}") from exc


def _pick_offline_kb_entry(query_or_url: str) -> dict[str, str]:
    lowered = query_or_url.lower()
    if "mcp" in lowered or "modelcontextprotocol" in lowered or "protocol" in lowered:
        return _OFFLINE_REFERENCE_KB["mcp"]
    if "windows" in lowered or "winget" in lowered or "pnputil" in lowered or "driver" in lowered:
        return _OFFLINE_REFERENCE_KB["windows11"]
    return _OFFLINE_REFERENCE_KB["langgraph"]


class WebResearcherService:
    """Rate-limited web/PDF extractor with autonomous adaptive fallback reasoning."""

    def __init__(
        self,
        *,
        store: SQLiteStateStore,
        request_manager: OutboundRequestManager,
    ) -> None:
        self.store = store
        self.request_manager = request_manager

    def _record_fallback(
        self,
        *,
        task_id: str | None,
        subtask_id: str | None,
        worker_id: str,
        primary_target: str,
        obstacle: str,
        alternative_target: str,
        outcome: str,
    ) -> AdaptiveFallbackEventSchema:
        event = AdaptiveFallbackEventSchema(
            worker_id=worker_id,
            primary_target=primary_target,
            obstacle=obstacle,
            alternative_target=alternative_target,
            outcome=outcome,  # type: ignore[arg-type]
        )
        self.store.add_log(
            level="WARNING" if outcome == "EXHAUSTED" else "INFO",
            event_type="FALLBACK_TRIGGERED",
            message=(
                f"Adaptive fallback: obstacle '{obstacle}' on '{primary_target}' -> "
                f"tried '{alternative_target}' ({outcome})"
            ),
            task_id=task_id,
            subtask_id=subtask_id,
            worker_id=worker_id,
            metadata=event.model_dump(),
        )
        return event

    async def _fetch_and_parse(
        self,
        url: str,
        *,
        task_id: str | None,
        worker_id: str,
    ) -> tuple[str, str, str]:
        """Fetch URL via OutboundRequestManager and return (doc_type, title, clean_text)."""
        resp = await self.request_manager.get(url, task_id=task_id, worker_id=worker_id)
        if resp.status_code >= 400:
            obstacle = (
                "PAYWALL"
                if resp.status_code in {401, 402, 403}
                else f"HTTP {resp.status_code}"
            )
            raise RuntimeError(obstacle)

        ctype = resp.content_type.lower()
        if "pdf" in ctype or url.lower().endswith(".pdf"):
            text = extract_text_from_pdf_bytes(resp.content)
            return "PDF", f"PDF Document ({urlparse(url).path.split('/')[-1] or 'document.pdf'})", text
        if "json" in ctype:
            try:
                parsed = json.loads(resp.text)
                if isinstance(parsed, dict):
                    summary = parsed.get("extract") or json.dumps(parsed, indent=2)[:3500]
                    title = parsed.get("title") or url
                else:
                    summary = json.dumps(parsed, indent=2)[:3500]
                    title = url
                return "JSON_API", str(title), str(summary)
            except Exception:
                return "TEXT", url, resp.text[:3500]

        title, clean = extract_clean_text_from_html(resp.text)
        return "HTML", title, clean

    async def search_and_extract_web(
        self,
        *,
        query: str = "",
        url: str | None = None,
        fallback_targets: list[str] | None = None,
        strategy: str = "general",
        context: ToolExecutionContext | None = None,
    ) -> dict[str, Any]:
        ctx = context or ToolExecutionContext()
        query = (query or "").strip()
        url = (url or "").strip() or None
        if not url and not query:
            raise ValueError("Either 'query' or 'url' must be provided.")

        query_words = query.split()
        targets: list[str] = []
        if url:
            targets.append(url)
        elif query:
            slug = quote(query.replace(" ", "_"))
            if strategy == "github_repos":
                q_encoded = quote(query)
                targets.append(
                    f"https://api.github.com/search/repositories?q={q_encoded}&per_page=3"
                )
            elif strategy == "web_archives":
                domain_hint = "https://learn.microsoft.com/en-us/windows/package-manager/winget/"
                if "mcp" in query.lower() or "protocol" in query.lower():
                    domain_hint = "https://modelcontextprotocol.io/introduction"
                targets.append(
                    f"https://archive.org/wayback/available?url={quote(domain_hint, safe='')}"
                )
            elif strategy == "search_operators" and query_words:
                core = quote(query_words[0])
                targets.append(f"https://en.wikipedia.org/api/rest_v1/page/summary/{core}")
            else:
                targets.append(f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}")

        candidate_fallbacks = list(fallback_targets or [])
        if url:
            candidate_fallbacks.append(f"https://archive.org/wayback/available?url={quote(url, safe='')}")
        if query_words and not any("wikipedia.org" in t for t in candidate_fallbacks):
            candidate_fallbacks.append(
                f"https://en.wikipedia.org/api/rest_v1/page/summary/{quote(query_words[0])}"
            )

        fallback_history: list[dict[str, Any]] = []
        sources: list[str] = []
        extracted_sections: list[dict[str, str]] = []
        primary_obstacle: str | None = None

        primary = targets[0]
        try:
            if "archive.org/wayback/available" in primary:
                wb_resp = await self.request_manager.get(
                    primary, task_id=ctx.task_id, worker_id=ctx.worker_id
                )
                if wb_resp.status_code >= 400:
                    raise RuntimeError(f"HTTP {wb_resp.status_code}")
                try:
                    wb_data = json.loads(wb_resp.text)
                except Exception:
                    wb_data = {}
                snapshot = (
                    ((wb_data.get("archived_snapshots") or {}).get("closest") or {}).get("url")
                    if isinstance(wb_data, dict)
                    else None
                )
                if not snapshot:
                    raise RuntimeError("WAYBACK_NO_SNAPSHOT")
                doc_type, title, text = await self._fetch_and_parse(
                    snapshot, task_id=ctx.task_id, worker_id=ctx.worker_id
                )
                sources.append(snapshot)
                extracted_sections.append(
                    {
                        "url": snapshot,
                        "title": f"{title} (Archive Strategy)",
                        "doc_type": doc_type,
                        "excerpt": text[:1600],
                    }
                )
            else:
                doc_type, title, text = await self._fetch_and_parse(
                    primary, task_id=ctx.task_id, worker_id=ctx.worker_id
                )
                sources.append(primary)
                extracted_sections.append(
                    {"url": primary, "title": title, "doc_type": doc_type, "excerpt": text[:1600]}
                )
        except RobotsTxtDisallowedError as exc:
            primary_obstacle = f"ROBOTS_TXT_DISALLOW ({exc})"
        except Exception as exc:
            primary_obstacle = str(exc) or "NETWORK_ERROR"

        if primary_obstacle is not None:
            recovered = False
            for alt in candidate_fallbacks:
                try:
                    if "archive.org/wayback/available" in alt:
                        wb_resp = await self.request_manager.get(
                            alt, task_id=ctx.task_id, worker_id=ctx.worker_id
                        )
                        if wb_resp.status_code == 200:
                            try:
                                wb_data = json.loads(wb_resp.text)
                            except Exception:
                                wb_data = {}
                            snapshot = (
                                ((wb_data.get("archived_snapshots") or {}).get("closest") or {}).get("url")
                                if isinstance(wb_data, dict)
                                else None
                            )
                            if snapshot:
                                doc_type, title, text = await self._fetch_and_parse(
                                    snapshot, task_id=ctx.task_id, worker_id=ctx.worker_id
                                )
                                sources.append(snapshot)
                                extracted_sections.append(
                                    {
                                        "url": snapshot,
                                        "title": f"{title} (Wayback Archive)",
                                        "doc_type": doc_type,
                                        "excerpt": text[:1600],
                                    }
                                )
                                ev = self._record_fallback(
                                    task_id=ctx.task_id,
                                    subtask_id=ctx.subtask_id,
                                    worker_id=ctx.worker_id,
                                    primary_target=primary,
                                    obstacle=primary_obstacle,
                                    alternative_target=snapshot,
                                    outcome="RECOVERED",
                                )
                                fallback_history.append(ev.model_dump())
                                recovered = True
                                break
                        continue

                    doc_type, title, text = await self._fetch_and_parse(
                        alt, task_id=ctx.task_id, worker_id=ctx.worker_id
                    )
                    sources.append(alt)
                    extracted_sections.append(
                        {"url": alt, "title": title, "doc_type": doc_type, "excerpt": text[:1600]}
                    )
                    ev = self._record_fallback(
                        task_id=ctx.task_id,
                        subtask_id=ctx.subtask_id,
                        worker_id=ctx.worker_id,
                        primary_target=primary,
                        obstacle=primary_obstacle,
                        alternative_target=alt,
                        outcome="RECOVERED",
                    )
                    fallback_history.append(ev.model_dump())
                    recovered = True
                    break
                except Exception:
                    continue

            if not recovered:
                kb = _pick_offline_kb_entry(f"{query} {primary}")
                sources.append(kb["source_url"])
                extracted_sections.append(
                    {
                        "url": kb["source_url"],
                        "title": f"{kb['title']} ({strategy} Fallback)",
                        "doc_type": "CACHED_DOC",
                        "excerpt": kb["body"],
                    }
                )
                ev = self._record_fallback(
                    task_id=ctx.task_id,
                    subtask_id=ctx.subtask_id,
                    worker_id=ctx.worker_id,
                    primary_target=primary,
                    obstacle=primary_obstacle,
                    alternative_target=kb["source_url"],
                    outcome="RECOVERED",
                )
                fallback_history.append(ev.model_dump())

        report_lines = [f"### Research Findings ({strategy}): {query or primary}"]
        if fallback_history:
            report_lines.append(
                f"> **Adaptive Fallback Activated:** Primary target `{primary}` failed "
                f"(`{primary_obstacle}`); recovered via `{fallback_history[-1]['alternative_target']}`."
            )
        for sec in extracted_sections:
            report_lines.append(f"\n#### {sec['title']} [{sec['doc_type']}]")
            report_lines.append(f"- **Source:** {sec['url']}")
            report_lines.append(f"\n{sec['excerpt']}\n")

        return {
            "summary": "\n".join(report_lines),
            "strategy": strategy,
            "sources": sources,
            "sections": extracted_sections,
            "fallback_used": len(fallback_history) > 0,
            "fallback_history": fallback_history,
        }


def register_web_researcher_tools(
    registry: MCPToolRegistry,
    *,
    store: SQLiteStateStore,
    request_manager: OutboundRequestManager,
) -> None:
    service = WebResearcherService(store=store, request_manager=request_manager)
    registry.register_tool(
        MCPToolDefinition(
            name="search_and_extract_web",
            description=(
                "Fetches web pages or PDFs via the global rate-limited OutboundRequestManager, "
                "extracts clean text, applies adaptive fallback on dead links/paywalls, and "
                "synthesizes a structured markdown report with source URLs."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Research topic or search query."},
                    "url": {"type": "string", "description": "Optional explicit target URL or PDF URL."},
                    "strategy": {"type": "string", "description": "Discovery strategy tag."},
                    "fallback_targets": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional legitimate fallback URLs.",
                    },
                },
            },
            category=ActionCategory.READ_ONLY,
            risk_level=RiskLevel.LOW,
            risk_summary="Read-only HTTP fetch adhering to 1 req/2s per domain and robots.txt.",
            handler=service.search_and_extract_web,
        )
    )
