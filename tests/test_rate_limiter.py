"""Automated verification tests for OutboundRequestManager rate limiting, robots.txt, User-Agent, and backoff."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.rate_limiter import OutboundRequestManager, RobotsTxtDisallowedError


@pytest.mark.asyncio
async def test_per_domain_rate_limiting_enforces_2_second_interval(tmp_path) -> None:
    """Verify 2 requests to the same domain with default 2.0s limit are spaced >= 1.95s apart."""
    store = SQLiteStateStore(tmp_path / "rate.db")
    request_timestamps: list[tuple[str, float]] = []
    observed_user_agents: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed_user_agents.append(request.headers.get("user-agent", ""))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        request_timestamps.append((str(request.url), time.monotonic()))
        return httpx.Response(200, text=f"<html><title>OK</title><body>{request.url.path}</body></html>")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        mgr = OutboundRequestManager(
            rate_limit_seconds=2.0,
            user_agent="AgentTasker-Test/1.0",
            strict_robots_txt=True,
            store=store,
            client=client,
        )
        # Skip robots check here so we measure the exact 2s interval between two page fetches
        r1 = await mgr.get("https://alpha.example.com/page1", skip_robots=True)
        r2 = await mgr.get("https://alpha.example.com/page2", skip_robots=True)

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert len(request_timestamps) == 2
    delta = request_timestamps[1][1] - request_timestamps[0][1]
    assert delta >= 1.95, f"Expected >= 1.95s gap for same domain, got {delta:.3f}s"
    assert all(ua == "AgentTasker-Test/1.0" for ua in observed_user_agents)


@pytest.mark.asyncio
async def test_different_domains_run_concurrently_without_blocking(tmp_path) -> None:
    """Verify requests to distinct domains do not serialize behind each other's 2s lock."""
    store = SQLiteStateStore(tmp_path / "multi_domain.db")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="ok")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        mgr = OutboundRequestManager(
            rate_limit_seconds=2.0,
            strict_robots_txt=False,
            store=store,
            client=client,
        )
        start = time.monotonic()
        await asyncio.gather(
            mgr.get("https://domain-one.test/a", skip_robots=True),
            mgr.get("https://domain-two.test/b", skip_robots=True),
            mgr.get("https://domain-three.test/c", skip_robots=True),
        )
        elapsed = time.monotonic() - start

    assert elapsed < 1.0, f"Cross-domain requests should run concurrently; took {elapsed:.3f}s"


@pytest.mark.asyncio
async def test_robots_txt_disallow_blocks_request(tmp_path) -> None:
    """Verify strict robots.txt compliance raises RobotsTxtDisallowedError on disallowed paths."""
    store = SQLiteStateStore(tmp_path / "robots.db")
    fetched_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        fetched_paths.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
        return httpx.Response(200, text="secret")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        mgr = OutboundRequestManager(
            rate_limit_seconds=0.05,
            user_agent="AgentTasker-LocalAssistant/1.0",
            strict_robots_txt=True,
            store=store,
            client=client,
        )
        with pytest.raises(RobotsTxtDisallowedError):
            await mgr.get("https://guarded.example.org/private/admin")

    # Verify /private/admin was NEVER fetched after robots.txt disallowed it
    assert fetched_paths == ["/robots.txt"]


@pytest.mark.asyncio
async def test_exponential_backoff_on_429_and_503(tmp_path) -> None:
    """Verify OutboundRequestManager retries with exponential backoff on HTTP 429 and 503."""
    store = SQLiteStateStore(tmp_path / "backoff.db")
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(429, text="Too Many Requests")
        if attempts["count"] == 2:
            return httpx.Response(503, text="Service Unavailable")
        return httpx.Response(200, text="Recovered OK")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        mgr = OutboundRequestManager(
            rate_limit_seconds=0.0,
            strict_robots_txt=False,
            max_backoff_retries=3,
            backoff_base_seconds=0.1,
            store=store,
            client=client,
        )
        res = await mgr.get("https://busy.example.net/data", skip_robots=True)

    assert res.status_code == 200
    assert res.retries_used == 2
    assert res.wait_seconds >= 0.25  # 0.1s + 0.2s backoff
    logs = store.list_logs(event_type="HTTP_BACKOFF_RETRY")
    assert len(logs) == 2
