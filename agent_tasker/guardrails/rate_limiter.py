"""Global OutboundRequestManager enforcing per-domain rate limits, robots.txt, User-Agent, and 429/503 backoff."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from agent_tasker.database import SQLiteStateStore


class RobotsTxtDisallowedError(Exception):
    """Raised when robots.txt forbids fetching the requested URL."""

    def __init__(self, url: str, user_agent: str) -> None:
        self.url = url
        self.user_agent = user_agent
        super().__init__(f"robots.txt disallows crawling '{url}' for User-Agent '{user_agent}'")


@dataclass
class RateLimitFetchResult:
    url: str
    status_code: int
    headers: dict[str, str]
    content: bytes
    text: str
    content_type: str
    retries_used: int = 0
    wait_seconds: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)


class OutboundRequestManager:
    """
    Centralized outbound HTTP manager.
    Enforces:
      - Per-domain rate limiting (default: max 1 request per 2.0 seconds per domain)
      - Strict robots.txt compliance per domain
      - Mandatory custom User-Agent header
      - Exponential backoff on HTTP 429 and 503 responses
    """

    def __init__(
        self,
        *,
        rate_limit_seconds: float = 2.0,
        user_agent: str = "AgentTasker-LocalAssistant/1.0 (Windows NT 10.0; Win64; x64; Ethical-Local-Agent)",
        strict_robots_txt: bool = True,
        max_backoff_retries: int = 3,
        backoff_base_seconds: float = 1.0,
        timeout_seconds: float = 12.0,
        store: SQLiteStateStore | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.rate_limit_seconds = float(rate_limit_seconds)
        self.user_agent = user_agent
        self.strict_robots_txt = strict_robots_txt
        self.max_backoff_retries = max_backoff_retries
        self.backoff_base_seconds = backoff_base_seconds
        self.timeout_seconds = timeout_seconds
        self.store = store
        self._external_client = client

        self._domain_locks: dict[str, asyncio.Lock] = {}
        self._last_request_at: dict[str, float] = {}
        self._robots_cache: dict[str, RobotFileParser | None] = {}
        self._robots_locks: dict[str, asyncio.Lock] = {}

    def _get_domain(self, url: str) -> str:
        parsed = urlparse(url)
        return (parsed.netloc or "localhost").lower()

    def _get_domain_lock(self, domain: str) -> asyncio.Lock:
        if domain not in self._domain_locks:
            self._domain_locks[domain] = asyncio.Lock()
        return self._domain_locks[domain]

    def _get_robots_lock(self, origin: str) -> asyncio.Lock:
        if origin not in self._robots_locks:
            self._robots_locks[origin] = asyncio.Lock()
        return self._robots_locks[origin]

    def _log(
        self,
        level: str,
        event_type: str,
        message: str,
        task_id: str | None = None,
        worker_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if self.store is not None:
            self.store.add_log(
                level=level,
                event_type=event_type,
                message=message,
                task_id=task_id,
                worker_id=worker_id,
                metadata=metadata,
            )

    async def _acquire_domain_slot(
        self, domain: str, *, task_id: str | None = None, worker_id: str | None = None
    ) -> float:
        lock = self._get_domain_lock(domain)
        async with lock:
            now = time.monotonic()
            last = self._last_request_at.get(domain)
            waited = 0.0
            if last is not None and self.rate_limit_seconds > 0:
                elapsed = now - last
                remaining = self.rate_limit_seconds - elapsed
                if remaining > 0:
                    waited = remaining
                    self._log(
                        "INFO",
                        "RATE_LIMIT_WAIT",
                        f"Rate limiter sleeping {remaining:.2f}s before requesting domain '{domain}'",
                        task_id=task_id,
                        worker_id=worker_id,
                        metadata={"domain": domain, "sleep_seconds": round(remaining, 3)},
                    )
                    await asyncio.sleep(remaining)
            self._last_request_at[domain] = time.monotonic()
            return waited

    async def _send_raw(self, client: httpx.AsyncClient, url: str) -> httpx.Response:
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/pdf,application/json;q=0.9,*/*;q=0.8",
        }
        return await client.get(url, headers=headers, follow_redirects=True)

    async def _check_robots_txt(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        task_id: str | None = None,
        worker_id: str | None = None,
    ) -> None:
        if not self.strict_robots_txt:
            return
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"}:
            return
        origin = f"{parsed.scheme}://{parsed.netloc}".lower()
        robots_url = f"{origin}/robots.txt"
        domain = self._get_domain(url)

        r_lock = self._get_robots_lock(origin)
        async with r_lock:
            if origin not in self._robots_cache:
                await self._acquire_domain_slot(domain, task_id=task_id, worker_id=worker_id)
                parser = RobotFileParser()
                parser.set_url(robots_url)
                try:
                    resp = await self._send_raw(client, robots_url)
                    if resp.status_code == 200:
                        parser.parse(resp.text.splitlines())
                        self._robots_cache[origin] = parser
                        self._log(
                            "INFO",
                            "ROBOTS_TXT_CHECK",
                            f"Loaded robots.txt for {origin} (HTTP 200)",
                            task_id=task_id,
                            worker_id=worker_id,
                            metadata={"origin": origin},
                        )
                    elif resp.status_code in {401, 403}:
                        # RFC 9309: 401/403 on robots.txt implies full disallow
                        parser.parse(["User-agent: *", "Disallow: /"])
                        self._robots_cache[origin] = parser
                    else:
                        # 404 or missing robots.txt -> allowed
                        self._robots_cache[origin] = None
                except Exception:
                    # Network unreachable for robots.txt -> let actual fetch attempt decide or fail cleanly
                    self._robots_cache[origin] = None

        cached_parser = self._robots_cache.get(origin)
        if cached_parser is not None and not cached_parser.can_fetch(self.user_agent, url):
            self._log(
                "WARNING",
                "ROBOTS_TXT_BLOCK",
                f"Blocked by robots.txt for {url}",
                task_id=task_id,
                worker_id=worker_id,
                metadata={"url": url, "user_agent": self.user_agent},
            )
            raise RobotsTxtDisallowedError(url, self.user_agent)

    async def get(
        self,
        url: str,
        *,
        task_id: str | None = None,
        worker_id: str | None = None,
        skip_robots: bool = False,
    ) -> RateLimitFetchResult:
        """
        Execute an HTTP GET request respecting:
          - robots.txt
          - per-domain rate limit (1 req / 2s default)
          - custom User-Agent
          - exponential backoff on HTTP 429 / 503
        """
        domain = self._get_domain(url)
        close_client = False
        client = self._external_client
        if client is None:
            client = httpx.AsyncClient(timeout=self.timeout_seconds)
            close_client = True

        total_wait = 0.0
        retries = 0
        try:
            if not skip_robots:
                await self._check_robots_txt(client, url, task_id=task_id, worker_id=worker_id)

            while True:
                total_wait += await self._acquire_domain_slot(
                    domain, task_id=task_id, worker_id=worker_id
                )
                response = await self._send_raw(client, url)

                if response.status_code in {429, 503} and retries < self.max_backoff_retries:
                    retry_after = response.headers.get("Retry-After")
                    if retry_after and retry_after.isdigit():
                        backoff = float(retry_after)
                    else:
                        backoff = self.backoff_base_seconds * (2**retries)
                    retries += 1
                    self._log(
                        "WARNING",
                        "HTTP_BACKOFF_RETRY",
                        f"HTTP {response.status_code} from '{domain}'; backing off {backoff:.2f}s (retry {retries}/{self.max_backoff_retries})",
                        task_id=task_id,
                        worker_id=worker_id,
                        metadata={
                            "url": url,
                            "status_code": response.status_code,
                            "retry": retries,
                            "backoff_seconds": backoff,
                        },
                    )
                    await asyncio.sleep(backoff)
                    total_wait += backoff
                    continue

                content_type = response.headers.get("content-type", "")
                text_body = ""
                if "pdf" not in content_type.lower():
                    text_body = response.text

                self._log(
                    "INFO",
                    "HTTP_FETCH",
                    f"HTTP {response.status_code} {url}",
                    task_id=task_id,
                    worker_id=worker_id,
                    metadata={
                        "domain": domain,
                        "status_code": response.status_code,
                        "retries": retries,
                        "wait_seconds": round(total_wait, 3),
                    },
                )
                return RateLimitFetchResult(
                    url=str(response.url),
                    status_code=response.status_code,
                    headers=dict(response.headers),
                    content=response.content,
                    text=text_body,
                    content_type=content_type,
                    retries_used=retries,
                    wait_seconds=total_wait,
                )
        finally:
            if close_client:
                await client.aclose()
