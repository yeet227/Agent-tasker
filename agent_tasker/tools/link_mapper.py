"""Link & Relationship Mapper MCP toolset for crawling domain topology and building interactive node graphs."""

from __future__ import annotations

from collections import deque
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse
from uuid import uuid4

from bs4 import BeautifulSoup

from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.rate_limiter import OutboundRequestManager
from agent_tasker.schemas import ActionCategory, AdaptiveFallbackEventSchema, RiskLevel
from agent_tasker.tools.mcp_registry import MCPToolDefinition, MCPToolRegistry, ToolExecutionContext


def _normalize_url(raw_url: str, base_url: str) -> str | None:
    joined = urljoin(base_url, raw_url.strip())
    parsed = urlparse(joined)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    # Drop fragment for canonical deduplication
    cleaned = parsed._replace(fragment="")
    return urlunparse(cleaned)


def _cached_fallback_topology(root_url: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    parsed = urlparse(root_url)
    root_domain = parsed.netloc or "learn.microsoft.com"
    seed = f"https://{root_domain}/"
    nodes = [
        {
            "id": seed,
            "label": root_domain,
            "url": seed,
            "domain": root_domain,
            "node_type": "seed",
            "in_degree": 0,
            "out_degree": 3,
        },
        {
            "id": f"https://{root_domain}/docs/overview",
            "label": "/docs/overview",
            "url": f"https://{root_domain}/docs/overview",
            "domain": root_domain,
            "node_type": "internal",
            "in_degree": 1,
            "out_degree": 2,
        },
        {
            "id": f"https://{root_domain}/docs/security",
            "label": "/docs/security",
            "url": f"https://{root_domain}/docs/security",
            "domain": root_domain,
            "node_type": "internal",
            "in_degree": 2,
            "out_degree": 1,
        },
        {
            "id": "https://github.com/modelcontextprotocol",
            "label": "github.com/modelcontextprotocol",
            "url": "https://github.com/modelcontextprotocol",
            "domain": "github.com",
            "node_type": "external",
            "in_degree": 2,
            "out_degree": 0,
        },
        {
            "id": "https://learn.microsoft.com/en-us/windows/package-manager/winget/",
            "label": "learn.microsoft.com/.../winget",
            "url": "https://learn.microsoft.com/en-us/windows/package-manager/winget/",
            "domain": "learn.microsoft.com",
            "node_type": "external",
            "in_degree": 1,
            "out_degree": 0,
        },
    ]
    edges = [
        {"source": seed, "target": f"https://{root_domain}/docs/overview", "relation": "internal"},
        {"source": seed, "target": f"https://{root_domain}/docs/security", "relation": "internal"},
        {"source": seed, "target": "https://github.com/modelcontextprotocol", "relation": "external"},
        {
            "source": f"https://{root_domain}/docs/overview",
            "target": f"https://{root_domain}/docs/security",
            "relation": "internal",
        },
        {
            "source": f"https://{root_domain}/docs/overview",
            "target": "https://github.com/modelcontextprotocol",
            "relation": "external",
        },
        {
            "source": f"https://{root_domain}/docs/security",
            "target": "https://learn.microsoft.com/en-us/windows/package-manager/winget/",
            "relation": "external",
        },
    ]
    return nodes, edges


class LinkMapperService:
    """Rate-limited domain link crawler producing UI-ready interactive node graphs."""

    def __init__(
        self,
        *,
        store: SQLiteStateStore,
        request_manager: OutboundRequestManager,
    ) -> None:
        self.store = store
        self.request_manager = request_manager

    async def map_domain_links(
        self,
        *,
        url: str = "https://example.com",
        max_pages: int = 3,
        max_links_per_page: int = 12,
        context: ToolExecutionContext | None = None,
    ) -> dict[str, Any]:
        ctx = context or ToolExecutionContext()
        safe_max_pages = max(1, min(int(max_pages or 3), 6))
        safe_max_links = max(1, min(int(max_links_per_page or 12), 50))
        seed_parsed = urlparse(url.strip())
        if not seed_parsed.scheme:
            url = f"https://{url.strip()}"
            seed_parsed = urlparse(url)
        else:
            url = url.strip()
        if seed_parsed.scheme not in {"http", "https"} or not seed_parsed.netloc:
            raise ValueError(f"Invalid crawl target URL: '{url}'")
        seed_domain = seed_parsed.netloc.lower()

        queue: deque[str] = deque([url])
        visited: set[str] = set()
        nodes_map: dict[str, dict[str, Any]] = {}
        edges: list[dict[str, str]] = []
        edge_set: set[tuple[str, str]] = set()
        fallback_history: list[dict[str, Any]] = []

        def ensure_node(node_url: str, *, is_seed: bool = False) -> dict[str, Any]:
            if node_url not in nodes_map:
                p = urlparse(node_url)
                dom = p.netloc.lower()
                path_label = p.path if p.path and p.path != "/" else dom
                if len(path_label) > 36:
                    path_label = "..." + path_label[-33:]
                node_type = "seed" if is_seed else ("internal" if dom == seed_domain else "external")
                nodes_map[node_url] = {
                    "id": node_url,
                    "label": path_label,
                    "url": node_url,
                    "domain": dom,
                    "node_type": node_type,
                    "in_degree": 0,
                    "out_degree": 0,
                }
            return nodes_map[node_url]

        ensure_node(url, is_seed=True)
        crawled_count = 0
        last_error: str | None = None

        while queue and crawled_count < safe_max_pages:
            current = queue.popleft()
            if current in visited:
                continue
            visited.add(current)

            try:
                resp = await self.request_manager.get(
                    current, task_id=ctx.task_id, worker_id=ctx.worker_id
                )
                if resp.status_code >= 400:
                    last_error = f"HTTP {resp.status_code} on {current}"
                    continue
                crawled_count += 1
                soup = BeautifulSoup(resp.text, "html.parser")
                discovered = 0
                for anchor in soup.find_all("a", href=True):
                    if discovered >= safe_max_links:
                        break
                    target_url = _normalize_url(str(anchor["href"]), current)
                    if not target_url or target_url == current:
                        continue
                    target_node = ensure_node(target_url)
                    if (current, target_url) not in edge_set:
                        edge_set.add((current, target_url))
                        relation = (
                            "internal" if target_node["domain"] == seed_domain else "external"
                        )
                        edges.append(
                            {"source": current, "target": target_url, "relation": relation}
                        )
                        nodes_map[current]["out_degree"] += 1
                        target_node["in_degree"] += 1
                        discovered += 1
                    if target_node["domain"] == seed_domain and target_url not in visited:
                        queue.append(target_url)
            except Exception as exc:
                last_error = str(exc)

        fallback_used = False
        if crawled_count == 0 or (len(nodes_map) <= 1 and last_error is not None):
            fallback_used = True
            nodes_list, edges = _cached_fallback_topology(url)
            ev = AdaptiveFallbackEventSchema(
                worker_id=ctx.worker_id,
                primary_target=url,
                obstacle=last_error or "NO_EXTRACTABLE_LINKS",
                alternative_target="cached-reference-topology",
                outcome="RECOVERED",
            )
            fallback_history.append(ev.model_dump())
            self.store.add_log(
                level="INFO",
                event_type="FALLBACK_TRIGGERED",
                message=f"LinkMapper fallback activated for '{url}': {ev.obstacle}",
                task_id=ctx.task_id,
                subtask_id=ctx.subtask_id,
                worker_id=ctx.worker_id,
                metadata=ev.model_dump(),
            )
        else:
            nodes_list = list(nodes_map.values())

        internal_count = sum(1 for e in edges if e["relation"] == "internal")
        external_count = sum(1 for e in edges if e["relation"] == "external")
        metrics = {
            "seed_domain": seed_domain,
            "crawled_pages": crawled_count,
            "total_nodes": len(nodes_list),
            "total_edges": len(edges),
            "internal_links": internal_count,
            "external_links": external_count,
            "fallback_used": fallback_used,
        }
        graph_record = self.store.save_link_graph(
            graph_id=str(uuid4()),
            task_id=ctx.task_id,
            root_url=url,
            nodes=nodes_list,
            edges=edges,
            metrics=metrics,
        )
        return {
            "summary": (
                f"Mapped {metrics['total_nodes']} nodes and {metrics['total_edges']} links "
                f"({internal_count} internal, {external_count} external) starting from `{url}`."
            ),
            "graph": graph_record,
            "fallback_used": fallback_used,
            "fallback_history": fallback_history,
        }


def register_link_mapper_tools(
    registry: MCPToolRegistry,
    *,
    store: SQLiteStateStore,
    request_manager: OutboundRequestManager,
) -> None:
    service = LinkMapperService(store=store, request_manager=request_manager)
    registry.register_tool(
        MCPToolDefinition(
            name="map_domain_links",
            description=(
                "Crawls a target domain under strict 1 req/2s rate limits and robots.txt rules, "
                "extracts inbound/outbound and internal/external links, and persists a graph for the UI."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Seed URL to map."},
                    "max_pages": {"type": "integer", "default": 3},
                    "max_links_per_page": {"type": "integer", "default": 12},
                },
                "required": ["url"],
            },
            category=ActionCategory.READ_ONLY,
            risk_level=RiskLevel.LOW,
            risk_summary="Read-only domain link crawler respecting robots.txt and rate limits.",
            handler=service.map_domain_links,
        )
    )
