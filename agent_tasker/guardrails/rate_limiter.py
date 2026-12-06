"""Global OutboundRequestManager enforcing per-domain rate limits, robots.txt, User-Agent, and 429/503 backoff."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse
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
      - Strict robots.txt compliance per domain (including across redirects)
      - Mandatory custom User-Agent header
      - Exponential backoff on HTTP 429 and 503 responses
    """

    def __init__(
        self,
        *,
        rate_limit_seconds: float = 2.0,
        user_agent: str = "AgentTasker-LocalAssistant/2.0 (Windows NT 10.0; Win64; x64; Ethical-Local-Agent)",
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

        self._domain_locks: dict[tuple[int, str], asyncio.Lock] = {}
        self._last_request_at: dict[str, float] = {}
        self._robots_cache: dict[str, RobotFileParser | None] = {}
        self._robots_locks: dict[tuple[int, str], asyncio.Lock] = {}

    @staticmethod
    def _validate_http_url(url: str) -> urlparse.__class__:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(f"Only http:// and https:// URLs are permitted (got '{url}').")
        return parsed  # type: ignore[return-value]

    def _get_domain(self, url: str) -> str:
        parsed = urlparse(url)
        return (parsed.netloc or "localhost").lower()

    def _get_domain_lock(self, domain: str) -> asyncio.Lock:
        loop_id = id(asyncio.get_running_loop())
        key = (loop_id, domain)
        if len(self._domain_locks) > 512:
            self._domain_locks = {k: v for k, v in self._domain_locks.items() if k[0] == loop_id}
        if key not in self._domain_locks:
            self._domain_locks[key] = asyncio.Lock()
        return self._domain_locks[key]

    def _get_robots_lock(self, origin: str) -> asyncio.Lock:
        loop_id = id(asyncio.get_running_loop())
        key = (loop_id, origin)
        if len(self._robots_locks) > 512:
            self._robots_locks = {k: v for k, v in self._robots_locks.items() if k[0] == loop_id}
        if key not in self._robots_locks:
            self._robots_locks[key] = asyncio.Lock()
        return self._robots_locks[key]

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
        return await client.get(url, headers=headers, follow_redirects=False)

    async def _fetch_robots_with_redirects(
        self,
        client: httpx.AsyncClient,
        robots_url: str,
        *,
        task_id: str | None = None,
        worker_id: str | None = None,
    ) -> httpx.Response:
        current_url = robots_url
        for _ in range(3):
            domain = self._get_domain(current_url)
            await self._acquire_domain_slot(domain, task_id=task_id, worker_id=worker_id)
            resp = await self._send_raw(client, current_url)
            location = resp.headers.get("location")
            if resp.status_code in {301, 302, 303, 307, 308} and location:
                next_url = urljoin(current_url, location)
                self._validate_http_url(next_url)
                current_url = next_url
                continue
            return resp
        return resp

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

        r_lock = self._get_robots_lock(origin)
        async with r_lock:
            if origin not in self._robots_cache:
                parser = RobotFileParser()
                parser.set_url(robots_url)
                try:
                    resp = await self._fetch_robots_with_redirects(
                        client, robots_url, task_id=task_id, worker_id=worker_id
                    )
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
                    # Do NOT cache None on transient network glitches so subsequent fetches re-check
                    return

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
          - http/https URL scheme safety
          - robots.txt (including cross-domain redirects)
          - per-domain rate limit (1 req / 2s default)
          - custom User-Agent
          - exponential backoff on HTTP 429 / 503
        """
        self._validate_http_url(url)

        close_client = False
        client = self._external_client
        if client is None:
            client = httpx.AsyncClient(timeout=self.timeout_seconds)
            close_client = True

        current_url = url
        redirects_followed = 0
        max_redirects = 5
        total_wait = 0.0
        retries = 0
        try:
            if not skip_robots:
                await self._check_robots_txt(client, current_url, task_id=task_id, worker_id=worker_id)

            while True:
                domain = self._get_domain(current_url)
                total_wait += await self._acquire_domain_slot(
                    domain, task_id=task_id, worker_id=worker_id
                )
                response = await self._send_raw(client, current_url)

                location = response.headers.get("location")
                if response.status_code in {301, 302, 303, 307, 308} and location:
                    if redirects_followed >= max_redirects:
                        raise RuntimeError(
                            f"Too many HTTP redirects (> {max_redirects}) for '{url}'"
                        )
                    next_url = urljoin(current_url, location)
                    self._validate_http_url(next_url)
                    redirects_followed += 1
                    if not skip_robots:
                        await self._check_robots_txt(
                            client, next_url, task_id=task_id, worker_id=worker_id
                        )
                    current_url = next_url
                    continue

                if response.status_code in {429, 503} and retries < self.max_backoff_retries:
                    retry_after = response.headers.get("Retry-After")
                    backoff = self.backoff_base_seconds * (2**retries)
                    if retry_after:
                        try:
                            backoff = float(retry_after)
                        except ValueError:
                            pass
                    backoff = min(60.0, max(0.0, backoff))
                    retries += 1
                    self._log(
                        "WARNING",
                        "HTTP_BACKOFF_RETRY",
                        f"HTTP {response.status_code} from '{domain}'; backing off {backoff:.2f}s (retry {retries}/{self.max_backoff_retries})",
                        task_id=task_id,
                        worker_id=worker_id,
                        metadata={
                            "url": current_url,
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
                    f"HTTP {response.status_code} {current_url}",
                    task_id=task_id,
                    worker_id=worker_id,
                    metadata={
                        "domain": domain,
                        "status_code": response.status_code,
                        "retries": retries,
                        "redirects": redirects_followed,
                        "wait_seconds": round(total_wait, 3),
                    },
                )
                return RateLimitFetchResult(
                    url=str(response.url) if getattr(response, "url", None) else current_url,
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
