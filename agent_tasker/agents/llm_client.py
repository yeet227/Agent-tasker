"""Unified LLM adapter supporting local Ollama, OpenAI, Anthropic, Gemini, and deterministic fallback."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from agent_tasker.config import Settings


class LLMClient:
    """Routes planning/synthesis prompts to local Ollama or configured cloud LLMs with safe fallback."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def active_provider_info(self) -> dict[str, Any]:
        provider = self.settings.llm_provider
        if provider == "ollama":
            return {
                "provider": "ollama",
                "model": self.settings.ollama_model,
                "fast_model": self.settings.ollama_fast_model,
                "model_tier": self.settings.model_tier,
                "endpoint": self.settings.ollama_base_url,
                "local_first": True,
            }
        if provider == "openai" and self.settings.openai_api_key:
            return {"provider": "openai", "model": self.settings.openai_model, "local_first": False}
        if provider == "anthropic" and self.settings.anthropic_api_key:
            return {
                "provider": "anthropic",
                "model": self.settings.anthropic_model,
                "local_first": False,
            }
        if provider == "gemini" and self.settings.gemini_api_key:
            return {"provider": "gemini", "model": self.settings.gemini_model, "local_first": False}
        return {"provider": "heuristic", "model": "deterministic-planner-v1", "local_first": True}

    async def complete_json(
        self, system_prompt: str, user_prompt: str, *, prefer_fast: bool = False
    ) -> dict[str, Any] | None:
        """Attempt structured JSON completion from configured LLM; returns None if unavailable."""
        provider = self.settings.llm_provider
        if provider == "heuristic":
            return None

        try:
            timeout = httpx.Timeout(connect=3.0, read=45.0, write=10.0, pool=5.0)
            async with httpx.AsyncClient(timeout=timeout) as client:
                if provider == "ollama":
                    target_model = (
                        self.settings.ollama_fast_model
                        if prefer_fast and self.settings.ollama_fast_model
                        else self.settings.ollama_model
                    )
                    resp = await client.post(
                        f"{self.settings.ollama_base_url.rstrip('/')}/api/chat",
                        json={
                            "model": target_model,
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": user_prompt},
                            ],
                            "format": "json",
                            "stream": False,
                        },
                    )
                    if resp.status_code == 200:
                        content = resp.json().get("message", {}).get("content", "")
                        return self._extract_json(content)

                elif provider == "openai" and self.settings.openai_api_key:
                    resp = await client.post(
                        "https://api.openai.com/v1/chat/completions",
                        headers={"Authorization": f"Bearer {self.settings.openai_api_key}"},
                        json={
                            "model": self.settings.openai_model,
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": user_prompt},
                            ],
                            "response_format": {"type": "json_object"},
                        },
                    )
                    if resp.status_code == 200:
                        content = resp.json()["choices"][0]["message"]["content"]
                        return self._extract_json(content)

                elif provider == "anthropic" and self.settings.anthropic_api_key:
                    resp = await client.post(
                        "https://api.anthropic.com/v1/messages",
                        headers={
                            "x-api-key": self.settings.anthropic_api_key,
                            "anthropic-version": "2023-06-01",
                        },
                        json={
                            "model": self.settings.anthropic_model,
                            "max_tokens": 1024,
                            "system": system_prompt,
                            "messages": [{"role": "user", "content": user_prompt}],
                        },
                    )
                    if resp.status_code == 200:
                        content = resp.json()["content"][0]["text"]
                        return self._extract_json(content)

                elif provider == "gemini" and self.settings.gemini_api_key:
                    url = (
                        f"https://generativelanguage.googleapis.com/v1beta/models/"
                        f"{self.settings.gemini_model}:generateContent?key={self.settings.gemini_api_key}"
                    )
                    resp = await client.post(
                        url,
                        json={
                            "contents": [
                                {
                                    "parts": [
                                        {"text": f"{system_prompt}\n\nUser goal:\n{user_prompt}"}
                                    ]
                                }
                            ]
                        },
                    )
                    if resp.status_code == 200:
                        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                        return self._extract_json(text)
        except Exception:
            return None
        return None

    @staticmethod
    def _extract_json(text: str) -> dict[str, Any] | None:
        try:
            parsed = json.loads(text)
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            match = re.search(r"\{.*\}", text, re.DOTALL)
            if match:
                try:
                    parsed = json.loads(match.group(0))
                    return parsed if isinstance(parsed, dict) else None
                except Exception:
                    return None
        return None
