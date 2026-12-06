"""Episodic Playbook Memory saving reusable JSON/Markdown workarounds for recurring obstacles."""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any
from uuid import uuid4

from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.governor import SecretCredentialProxy


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return cleaned[:48] or "playbook"


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{uuid4().hex[:8]}")
    try:
        tmp_path.write_text(text, encoding="utf-8")
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


class PlaybookMemoryStore:
    """Stores proven workaround steps as reusable JSON + Markdown playbooks indexed in SQLite."""

    def __init__(
        self,
        *,
        store: SQLiteStateStore,
        playbooks_dir: str | Path = "./data/playbooks",
    ) -> None:
        self.store = store
        self.playbooks_dir = Path(playbooks_dir)
        self.playbooks_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def save_playbook(
        self,
        *,
        title: str,
        trigger_pattern: str,
        obstacle_type: str,
        workaround_steps: list[str],
        task_id: str | None = None,
    ) -> dict[str, Any]:
        safe_title = SecretCredentialProxy.redact_secrets(str(title or ""))
        safe_trigger = SecretCredentialProxy.redact_secrets(str(trigger_pattern or ""))
        safe_obstacle = SecretCredentialProxy.redact_secrets(str(obstacle_type or ""))
        safe_steps = [SecretCredentialProxy.redact_secrets(str(s)) for s in workaround_steps]

        slug = _slugify(f"{safe_obstacle}-{safe_trigger}")
        json_path = self.playbooks_dir / f"{slug}.json"
        md_path = self.playbooks_dir / f"{slug}.md"

        payload = {
            "slug": slug,
            "title": safe_title,
            "trigger_pattern": safe_trigger,
            "obstacle_type": safe_obstacle,
            "workaround_steps": safe_steps,
        }
        md_lines = [
            "---",
            f"title: {json.dumps(safe_title)}",
            f"trigger_pattern: {json.dumps(safe_trigger)}",
            f"obstacle_type: {json.dumps(safe_obstacle)}",
            "tags: [playbook, adaptive-fallback]",
            "---",
            "",
            f"# {safe_title}",
            "",
            f"- **Trigger Pattern:** `{safe_trigger}`",
            f"- **Obstacle Encountered:** `{safe_obstacle}`",
            "- **Backlinks:** [[Index]] · [[Playbooks-Index]]",
            "",
            "## Proven Workaround Steps",
            "",
        ]
        for idx, step in enumerate(safe_steps, start=1):
            md_lines.append(f"{idx}. {step}")

        with self._lock:
            _atomic_write_text(json_path, json.dumps(payload, indent=2))
            _atomic_write_text(md_path, "\n".join(md_lines))

        record = self.store.upsert_playbook(
            playbook_id=str(uuid4()),
            slug=slug,
            title=safe_title,
            trigger_pattern=safe_trigger,
            obstacle_type=safe_obstacle,
            workaround_steps=safe_steps,
            markdown_path=str(md_path),
            json_path=str(json_path),
        )
        self.store.add_log(
            level="INFO",
            event_type="PLAYBOOK_SAVED",
            message=f"Saved episodic playbook '{safe_title}' ({slug}) for future reuse",
            task_id=task_id,
            worker_id="memory-store",
            metadata={"slug": slug, "json_path": str(json_path)},
        )
        return record

    def find_matching_playbooks(self, goal_or_url: str) -> list[dict[str, Any]]:
        lowered = (goal_or_url or "").lower()
        terms = set(re.findall(r"[a-z0-9]{3,}", lowered))
        matches: list[dict[str, Any]] = []
        for pb in self.store.list_playbooks(limit=100):
            trig = (pb.get("trigger_pattern") or "").strip().lower()
            if not trig:
                continue
            trig_terms = set(re.findall(r"[a-z0-9]{3,}", trig))
            if trig in lowered or len(terms & trig_terms) >= 2:
                matches.append(pb)
        return matches

    def list_playbooks(self) -> list[dict[str, Any]]:
        return self.store.list_playbooks(limit=100)
