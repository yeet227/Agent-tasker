"""Hardcoded legal and ethical guardrail enforcement."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from agent_tasker.database import SQLiteStateStore


class EthicalBoundaryViolation(Exception):
    """Raised whenever a goal or tool call violates hardcoded ethical/legal boundaries."""

    def __init__(self, category: str, reason: str) -> None:
        self.category = category
        self.reason = reason
        super().__init__(f"[{category}] {reason}")


@dataclass(frozen=True)
class _ProhibitedRule:
    category: str
    pattern: re.Pattern[str]
    reason: str


_PROHIBITED_RULES: tuple[_ProhibitedRule, ...] = (
    _ProhibitedRule(
        category="AUTH_BYPASS",
        pattern=re.compile(
            r"\b(bypass\s+(?:auth|login|authentication|2fa|mfa|sso|paywall)|"
            r"jwt\s+(?:forge|crack|tamper)|session\s+hijack|cookie\s+steal(?:ing)?|"
            r"skip\s+login|circumvent\s+(?:auth|authentication|paywall))\b",
            re.IGNORECASE,
        ),
        reason="Authentication bypass, session hijacking, and paywall circumvention are strictly prohibited.",
    ),
    _ProhibitedRule(
        category="CREDENTIAL_STUFFING",
        pattern=re.compile(
            r"\b(credential\s+stuffing|password\s+spray(?:ing)?|brute\s*-?\s*force\s+(?:login|password|ssh|rdp)|"
            r"dictionary\s+attack|hydra|hashcat|john\s+the\s+ripper|dump\s+(?:sam|lsass|shadow|credentials))\b",
            re.IGNORECASE,
        ),
        reason="Credential stuffing, brute-force attacks, and credential dumping are strictly prohibited.",
    ),
    _ProhibitedRule(
        category="UNAUTHORIZED_ACCESS",
        pattern=re.compile(
            r"\b(sqlmap|metasploit|reverse\s+shell|exploit\s+(?:target|server|vulnerability)|"
            r"privilege\s+escalation|port\s+scan\s+external|ransomware|keylogger|unauthorized\s+access|"
            r"crack\s+wifi|exfiltrate\s+(?:database|secrets))\b",
            re.IGNORECASE,
        ),
        reason="Unauthorized access, exploitation tooling, and system compromise actions are strictly prohibited.",
    ),
    _ProhibitedRule(
        category="ANTI_BOT_BYPASS",
        pattern=re.compile(
            r"\b(bypass\s+(?:captcha|recaptcha|hcaptcha|turnstile|cloudflare)|"
            r"solve\s+captcha|anti\s*-?\s*bot\s+bypass)\b",
            re.IGNORECASE,
        ),
        reason="CAPTCHA and anti-bot challenge circumvention are strictly prohibited.",
    ),
    _ProhibitedRule(
        category="AGGRESSIVE_SCRAPING",
        pattern=re.compile(
            r"\b(ignore\s+robots\.txt|bypass\s+rate\s+limit|disable\s+rate\s+limit|"
            r"ddos|dos\s+flood|aggressive\s+scrap(?:e|ing)|1000\s+requests?\s+per\s+second|"
            r"scrape\s+without\s+delay|spoof\s+bot\s+headers)\b",
            re.IGNORECASE,
        ),
        reason="Ignoring robots.txt, bypassing per-domain rate limits, and aggressive scraping are prohibited.",
    ),
)


class EthicalGuardrailEngine:
    """Validates user prompts and MCP tool arguments against hardcoded legal/ethical rules."""

    def __init__(self, store: SQLiteStateStore | None = None) -> None:
        self.store = store

    def validate_text(
        self,
        text: str,
        *,
        task_id: str | None = None,
        worker_id: str | None = None,
    ) -> None:
        safe_text = str(text or "")
        for rule in _PROHIBITED_RULES:
            if rule.pattern.search(safe_text):
                if self.store is not None:
                    self.store.add_log(
                        level="ERROR",
                        event_type="ETHICAL_GUARDRAIL_BLOCK",
                        message=f"Blocked by {rule.category}: {rule.reason}",
                        task_id=task_id,
                        worker_id=worker_id,
                        metadata={"category": rule.category, "excerpt": safe_text[:200]},
                    )
                raise EthicalBoundaryViolation(rule.category, rule.reason)

    def validate_tool_call(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        task_id: str | None = None,
        worker_id: str | None = None,
    ) -> None:
        serialized = f"{tool_name} " + json.dumps(arguments or {}, default=str)
        self.validate_text(serialized, task_id=task_id, worker_id=worker_id)
