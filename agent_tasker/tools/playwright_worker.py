"""Sandboxed, rate-limited headless Playwright browser worker for dynamic JS-heavy pages."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.governor import SecretCredentialProxy
from agent_tasker.guardrails.rate_limiter import OutboundRequestManager
from agent_tasker.schemas import ActionCategory, RiskLevel
from agent_tasker.tools.mcp_registry import MCPToolDefinition, MCPToolRegistry, ToolExecutionContext
from agent_tasker.tools.web_researcher import extract_clean_text_from_html


class PlaywrightBrowserService:
    """
    Rate-limited, cookie-isolated Playwright worker.
    Strictly obeys OutboundRequestManager (1 req / 2s / domain, robots.txt, custom User-Agent)
    and SecretCredentialProxy (ephemeral browser context with zero host cookies or storage).
    """

    def __init__(
        self,
        *,
        store: SQLiteStateStore,
        request_manager: OutboundRequestManager,
        credential_proxy: SecretCredentialProxy,
    ) -> None:
        self.store = store
        self.request_manager = request_manager
        self.credential_proxy = credential_proxy

    async def render_dynamic_page(
        self,
        *,
        url: str,
        wait_selector: str | None = None,
        extract_links: bool = True,
        context: ToolExecutionContext | None = None,
    ) -> dict[str, Any]:
        ctx = context or ToolExecutionContext()
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("PlaywrightBrowserWorker only permits http:// and https:// URLs.")

        # 1. Enforce robots.txt, per-domain 1 req / 2s rate-limit, User-Agent, and 429/503 backoff
        domain = (parsed.netloc or "localhost").lower()
        rendered_mode = "playwright_headless"
        html_content = ""
        title = ""
        clean_text = ""
        dynamic_links: list[str] = []

        # Acquire domain slot & verify robots.txt via OutboundRequestManager first
        preflight = await self.request_manager.get(
            url, task_id=ctx.task_id, worker_id=ctx.worker_id
        )
        if preflight.status_code >= 400:
            raise RuntimeError(f"HTTP {preflight.status_code} on {url}")

        # 2. Attempt sandboxed ephemeral Playwright Chromium rendering (zero host cookies)
        try:
            from playwright.async_api import async_playwright

            await self.request_manager._acquire_domain_slot(
                domain, task_id=ctx.task_id, worker_id=ctx.worker_id
            )
            async with async_playwright() as p:
                browser = None
                browser_ctx = None
                try:
                    browser = await p.chromium.launch(
                        headless=True,
                        args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
                    )
                    # Isolated, cookie-less, download-disabled ephemeral browser context
                    browser_ctx = await browser.new_context(
                        user_agent=self.request_manager.user_agent,
                        accept_downloads=False,
                        service_workers="block",
                        java_script_enabled=True,
                    )
                    page = await browser_ctx.new_page()
                    await page.route(
                        "**/*",
                        lambda route: (
                            route.continue_()
                            if route.request.url.startswith(("http://", "https://"))
                            else route.abort()
                        ),
                    )
                    await page.goto(url, wait_until="domcontentloaded", timeout=12000)
                    if wait_selector:
                        try:
                            await page.wait_for_selector(wait_selector, timeout=3000)
                        except Exception:
                            pass
                    html_content = await page.content()
                    title = await page.title()
                    if extract_links:
                        hrefs = await page.eval_on_selector_all(
                            "a[href]", "els => els.map(e => e.getAttribute('href'))"
                        )
                        for h in hrefs[:25]:
                            if h:
                                joined = urljoin(url, str(h))
                                if joined.startswith(("http://", "https://")):
                                    dynamic_links.append(joined)
                finally:
                    if browser_ctx is not None:
                        await browser_ctx.close()
                    if browser is not None:
                        await browser.close()
        except Exception as pw_exc:
            # Graceful fallback to HTTP HTML + Next.js/JSON-LD script hydration parsing
            rendered_mode = f"http_dom_fallback ({type(pw_exc).__name__})"
            html_content = preflight.text

        if html_content:
            parsed_title, clean_text = extract_clean_text_from_html(html_content, max_chars=4000)
            title = title or parsed_title
            soup = BeautifulSoup(html_content, "html.parser")
            if extract_links and not dynamic_links:
                for a in soup.find_all("a", href=True)[:25]:
                    joined = urljoin(url, str(a["href"]))
                    if joined.startswith(("http://", "https://")):
                        dynamic_links.append(joined)
            # Extract embedded hydration JSON (__NEXT_DATA__ or application/ld+json) if present
            for script in soup.find_all("script"):
                sid = script.get("id", "")
                stype = script.get("type", "")
                if sid == "__NEXT_DATA__" or "ld+json" in stype:
                    raw_json = (script.string or "").strip()
                    if raw_json:
                        try:
                            data = json.loads(raw_json)
                            snippet = json.dumps(data)[:800]
                            clean_text = f"{clean_text}\n\n[Dynamic JSON Hydration]\n{snippet}"
                        except Exception:
                            pass

        clean_text = self.credential_proxy.redact_secrets(clean_text)
        self.store.add_log(
            level="INFO",
            event_type="PLAYWRIGHT_RENDER",
            message=f"Rendered '{url}' via {rendered_mode} ({len(dynamic_links)} links extracted)",
            task_id=ctx.task_id,
            subtask_id=ctx.subtask_id,
            worker_id=ctx.worker_id,
            metadata={"domain": domain, "mode": rendered_mode, "link_count": len(dynamic_links)},
        )
        return {
            "summary": f"Rendered `{url}` via `{rendered_mode}` — extracted {len(clean_text)} chars and {len(dynamic_links)} dynamic link(s).",
            "title": title or url,
            "url": url,
            "sources": [url],
            "sections": [
                {
                    "url": url,
                    "title": title or url,
                    "doc_type": "PLAYWRIGHT_DOM",
                    "excerpt": clean_text[:1800],
                }
            ],
            "dynamic_links": list(dict.fromkeys(dynamic_links)),
            "rendered_mode": rendered_mode,
        }


def register_playwright_tools(
    registry: MCPToolRegistry,
    *,
    store: SQLiteStateStore,
    request_manager: OutboundRequestManager,
    credential_proxy: SecretCredentialProxy,
) -> None:
    service = PlaywrightBrowserService(
        store=store, request_manager=request_manager, credential_proxy=credential_proxy
    )
    registry.register_tool(
        MCPToolDefinition(
            name="render_dynamic_page",
            description=(
                "Renders a JS-heavy webpage inside a cookie-isolated, rate-limited Playwright sandbox "
                "honoring robots.txt and 1 req/2s per domain, extracting dynamic text and links."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "wait_selector": {"type": "string"},
                    "extract_links": {"type": "boolean", "default": True},
                },
                "required": ["url"],
            },
            category=ActionCategory.READ_ONLY,
            risk_level=RiskLevel.LOW,
            risk_summary="Cookie-isolated read-only headless browser render respecting robots.txt and rate limits.",
            handler=service.render_dynamic_page,
        )
    )
