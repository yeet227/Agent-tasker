"""Configuration management for Agent-Tasker."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM Provider configuration
    llm_provider: Literal["ollama", "openai", "anthropic", "gemini", "heuristic"] = Field(
        default="ollama"
    )
    ollama_base_url: str = Field(default="http://localhost:11434")
    ollama_model: str = Field(default="llama3.1:8b")

    openai_api_key: str = Field(default="")
    openai_model: str = Field(default="gpt-4o-mini")

    anthropic_api_key: str = Field(default="")
    anthropic_model: str = Field(default="claude-3-5-sonnet-latest")

    gemini_api_key: str = Field(default="")
    gemini_model: str = Field(default="gemini-2.0-flash")

    # Orchestration & storage
    max_concurrent_workers: int = Field(default=4, ge=1, le=32)
    database_path: str = Field(default="./data/agent_tasker.db")

    # Server protection & ethical crawling
    per_domain_rate_limit_seconds: float = Field(default=2.0, ge=0.0)
    user_agent: str = Field(
        default="AgentTasker-LocalAssistant/1.0 (Windows NT 10.0; Win64; x64; Ethical-Local-Agent)"
    )
    strict_robots_txt: bool = Field(default=True)
    max_backoff_retries: int = Field(default=3, ge=0, le=10)
    backoff_base_seconds: float = Field(default=1.0, ge=0.05)
    http_timeout_seconds: float = Field(default=12.0, ge=1.0)

    # Windows 11 OS & HITL safety controls
    target_os_profile: Literal["windows11", "auto"] = Field(default="windows11")
    hitl_execution_mode: Literal["dry_run", "live"] = Field(default="dry_run")

    # Web Server
    host: str = Field(default="127.0.0.1")
    port: int = Field(default=8000)

    def ensure_db_dir(self) -> Path:
        db_path = Path(self.database_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        return db_path


def get_settings() -> Settings:
    """Return a fresh Settings instance."""
    return Settings()
