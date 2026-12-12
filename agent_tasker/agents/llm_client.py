"""Unified LLM adapter supporting local Ollama, OpenAI, Anthropic, Gemini, and deterministic fallback."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from agent_tasker.config import Settings
from agent_tasker.models.manager import candidate_ollama_urls, normalize_model_matches


def _pick_installed_model(
    target_model: str,
    fast_model: str | None,
    installed_models: list[str],
) -> str | None:
    """Resolve the best matching installed Ollama model name when target returns 404."""
    if not installed_models:
        return None
    for candidate in (target_model, fast_model or ""):
        clean = candidate.strip()
        if not clean:
            continue
        for inst in installed_models:
            if normalize_model_matches(clean, {inst}):
                return inst
    return installed_models[0]


class LLMClient:
    """Routes chat/planning/synthesis prompts to local Ollama or configured cloud LLMs with safe fallback."""

    def __init__(self, settings: Settings, http_client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._http_client = http_client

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

    async def _get_installed_ollama_models(
        self, client: httpx.AsyncClient, url: str
    ) -> list[str]:
        try:
            resp = await client.get(f"{url}/api/tags")
            if resp.status_code == 200:
                data = resp.json()
                return [
                    str(m.get("name", "")).strip()
                    for m in data.get("models", [])
                    if m.get("name")
                ]
        except Exception:
            pass
        return []

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        model_override: str | None = None,
        system_prompt: str | None = None,
        prefer_fast: bool = False,
    ) -> dict[str, Any]:
        """Run a conversational/text completion against configured LLM with installed-model fallback."""
        provider = self.settings.llm_provider
        if provider == "heuristic":
            return {
                "ok": False,
                "content": "",
                "provider": "heuristic",
                "model": "deterministic-planner-v1",
                "fallback_model_used": False,
                "error": (
                    "LLM_PROVIDER is set to 'heuristic'. Set LLM_PROVIDER=ollama in .env "
                    "(or select a cloud API key) to enable conversational AI inference."
                ),
            }

        clean_msgs: list[dict[str, str]] = []
        if system_prompt and system_prompt.strip():
            clean_msgs.append({"role": "system", "content": system_prompt.strip()})
        for msg in messages:
            role = str(msg.get("role", "user")).strip().lower()
            if role not in {"system", "user", "assistant"}:
                role = "user"
            content = str(msg.get("content", "")).strip()
            if content:
                clean_msgs.append({"role": role, "content": content})
        if not clean_msgs:
            return {
                "ok": False,
                "content": "",
                "provider": provider,
                "model": self.settings.ollama_model,
                "fallback_model_used": False,
                "error": "Message cannot be empty.",
            }

        close_client = False
        client = self._http_client
        if client is None:
            client = httpx.AsyncClient(
                timeout=httpx.Timeout(connect=3.0, read=180.0, write=15.0, pool=5.0)
            )
            close_client = True

        try:
            if provider == "ollama":
                target_model = (model_override or "").strip() or (
                    self.settings.ollama_fast_model
                    if prefer_fast and self.settings.ollama_fast_model
                    else self.settings.ollama_model
                )
                last_err = ""
                for url in candidate_ollama_urls(self.settings.ollama_base_url):
                    try:
                        resp = await client.post(
                            f"{url}/api/chat",
                            json={
                                "model": target_model,
                                "messages": clean_msgs,
                                "stream": False,
                            },
                        )
                    except Exception as exc:
                        last_err = str(exc)
                        continue

                    body_error = ""
                    if resp.status_code == 200:
                        body = resp.json()
                        if isinstance(body, dict) and body.get("error"):
                            body_error = str(body["error"])
                        else:
                            text = str((body or {}).get("message", {}).get("content", "")).strip()
                            if text:
                                return {
                                    "ok": True,
                                    "content": text,
                                    "provider": "ollama",
                                    "model": target_model,
                                    "fallback_model_used": False,
                                    "error": None,
                                }
                            return {
                                "ok": False,
                                "content": "",
                                "provider": "ollama",
                                "model": target_model,
                                "fallback_model_used": False,
                                "error": f"Model '{target_model}' returned an empty response.",
                            }

                    # If configured/requested model is missing locally, resolve an installed Ollama model
                    err_probe = body_error or (resp.text or "")
                    if resp.status_code == 404 or "not found" in err_probe.lower():
                        installed = await self._get_installed_ollama_models(client, url)
                        resolved = _pick_installed_model(
                            target_model, self.settings.ollama_fast_model, installed
                        )
                        if resolved and resolved != target_model:
                            try:
                                retry_resp = await client.post(
                                    f"{url}/api/chat",
                                    json={
                                        "model": resolved,
                                        "messages": clean_msgs,
                                        "stream": False,
                                    },
                                )
                                if retry_resp.status_code == 200:
                                    retry_body = retry_resp.json()
                                    if isinstance(retry_body, dict) and retry_body.get("error"):
                                        return {
                                            "ok": False,
                                            "content": "",
                                            "provider": "ollama",
                                            "model": resolved,
                                            "fallback_model_used": True,
                                            "error": str(retry_body["error"]),
                                        }
                                    text = str(
                                        (retry_body or {}).get("message", {}).get("content", "")
                                    ).strip()
                                    if text:
                                        return {
                                            "ok": True,
                                            "content": text,
                                            "provider": "ollama",
                                            "model": resolved,
                                            "fallback_model_used": True,
                                            "error": None,
                                        }
                            except Exception as exc:
                                last_err = str(exc)
                                break
                        return {
                            "ok": False,
                            "content": "",
                            "provider": "ollama",
                            "model": target_model,
                            "fallback_model_used": False,
                            "error": (
                                f"Model '{target_model}' is not installed in Ollama yet"
                                + (f" (installed: {', '.join(installed)})" if installed else " and no local models are installed yet")
                                + ". Open the 'Local AI Models' tab to pull a model."
                            ),
                        }

                    if body_error:
                        return {
                            "ok": False,
                            "content": "",
                            "provider": "ollama",
                            "model": target_model,
                            "fallback_model_used": False,
                            "error": f"Ollama error: {body_error}",
                        }

                    return {
                        "ok": False,
                        "content": "",
                        "provider": "ollama",
                        "model": target_model,
                        "fallback_model_used": False,
                        "error": f"Ollama returned HTTP {resp.status_code}: {(resp.text or '')[:200]}",
                    }

                return {
                    "ok": False,
                    "content": "",
                    "provider": "ollama",
                    "model": target_model,
                    "fallback_model_used": False,
                    "error": (
                        f"Local Ollama service is not reachable at {self.settings.ollama_base_url}. "
                        "Open the 'Local AI Models' tab and click 'Start Local Ollama' (or run install_models.ps1)."
                        + (f" ({last_err})" if last_err else "")
                    ),
                }

            if provider == "openai" and self.settings.openai_api_key:
                target = (model_override or "").strip() or self.settings.openai_model
                resp = await client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {self.settings.openai_api_key}"},
                    json={"model": target, "messages": clean_msgs},
                )
                if resp.status_code == 200:
                    text = str(resp.json()["choices"][0]["message"]["content"]).strip()
                    return {
                        "ok": True,
                        "content": text,
                        "provider": "openai",
                        "model": target,
                        "fallback_model_used": False,
                        "error": None,
                    }
                return {
                    "ok": False,
                    "content": "",
                    "provider": "openai",
                    "model": target,
                    "fallback_model_used": False,
                    "error": f"OpenAI API returned HTTP {resp.status_code}",
                }

            if provider == "anthropic" and self.settings.anthropic_api_key:
                target = (model_override or "").strip() or self.settings.anthropic_model
                sys_text = "\n".join(m["content"] for m in clean_msgs if m["role"] == "system")
                non_sys = [m for m in clean_msgs if m["role"] != "system"]
                payload: dict[str, Any] = {
                    "model": target,
                    "max_tokens": 1024,
                    "messages": non_sys or [{"role": "user", "content": "Hello"}],
                }
                if sys_text:
                    payload["system"] = sys_text
                resp = await client.post(
                    "https://api.anthropic.com/v1/messages",
                    headers={
                        "x-api-key": self.settings.anthropic_api_key,
                        "anthropic-version": "2023-06-01",
                    },
                    json=payload,
                )
                if resp.status_code == 200:
                    text = str(resp.json()["content"][0]["text"]).strip()
                    return {
                        "ok": True,
                        "content": text,
                        "provider": "anthropic",
                        "model": target,
                        "fallback_model_used": False,
                        "error": None,
                    }
                return {
                    "ok": False,
                    "content": "",
                    "provider": "anthropic",
                    "model": target,
                    "fallback_model_used": False,
                    "error": f"Anthropic API returned HTTP {resp.status_code}",
                }

            if provider == "gemini" and self.settings.gemini_api_key:
                target = (model_override or "").strip() or self.settings.gemini_model
                combined = "\n".join(f"{m['role']}: {m['content']}" for m in clean_msgs)
                url = (
                    f"https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{target}:generateContent?key={self.settings.gemini_api_key}"
                )
                resp = await client.post(url, json={"contents": [{"parts": [{"text": combined}]}]})
                if resp.status_code == 200:
                    text = str(resp.json()["candidates"][0]["content"]["parts"][0]["text"]).strip()
                    return {
                        "ok": True,
                        "content": text,
                        "provider": "gemini",
                        "model": target,
                        "fallback_model_used": False,
                        "error": None,
                    }
                return {
                    "ok": False,
                    "content": "",
                    "provider": "gemini",
                    "model": target,
                    "fallback_model_used": False,
                    "error": f"Gemini API returned HTTP {resp.status_code}",
                }

            return {
                "ok": False,
                "content": "",
                "provider": provider,
                "model": self.settings.ollama_model,
                "fallback_model_used": False,
                "error": f"Provider '{provider}' is not configured with credentials.",
            }
        except Exception as exc:
            return {
                "ok": False,
                "content": "",
                "provider": provider,
                "model": model_override or self.settings.ollama_model,
                "fallback_model_used": False,
                "error": str(exc),
            }
        finally:
            if close_client:
                await client.aclose()

    async def complete_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        model_override: str | None = None,
        prefer_fast: bool = False,
    ) -> str | None:
        """Convenience wrapper returning plain text from the active LLM, or None if unavailable."""
        res = await self.chat(
            [{"role": "user", "content": user_prompt}],
            model_override=model_override,
            system_prompt=system_prompt,
            prefer_fast=prefer_fast,
        )
        return res["content"] if res.get("ok") and res.get("content") else None

    async def complete_json(
        self, system_prompt: str, user_prompt: str, *, prefer_fast: bool = False
    ) -> dict[str, Any] | None:
        """Attempt structured JSON completion from configured LLM; returns None if unavailable."""
        provider = self.settings.llm_provider
        if provider == "heuristic":
            return None

        close_client = False
        client = self._http_client
        if client is None:
            client = httpx.AsyncClient(
                timeout=httpx.Timeout(connect=3.0, read=90.0, write=10.0, pool=5.0)
            )
            close_client = True

        try:
            if provider == "ollama":
                target_model = (
                    self.settings.ollama_fast_model
                    if prefer_fast and self.settings.ollama_fast_model
                    else self.settings.ollama_model
                )
                for url in candidate_ollama_urls(self.settings.ollama_base_url):
                    try:
                        resp = await client.post(
                            f"{url}/api/chat",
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
                    except Exception:
                        continue

                    if resp.status_code == 200:
                        content = resp.json().get("message", {}).get("content", "")
                        return self._extract_json(content)

                    if resp.status_code == 404:
                        installed = await self._get_installed_ollama_models(client, url)
                        resolved = _pick_installed_model(
                            target_model, self.settings.ollama_fast_model, installed
                        )
                        if resolved and resolved != target_model:
                            retry_resp = await client.post(
                                f"{url}/api/chat",
                                json={
                                    "model": resolved,
                                    "messages": [
                                        {"role": "system", "content": system_prompt},
                                        {"role": "user", "content": user_prompt},
                                    ],
                                    "format": "json",
                                    "stream": False,
                                },
                            )
                            if retry_resp.status_code == 200:
                                content = retry_resp.json().get("message", {}).get("content", "")
                                return self._extract_json(content)
                    break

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
        finally:
            if close_client:
                await client.aclose()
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
