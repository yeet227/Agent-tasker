"""Episodic Playbook Memory saving reusable JSON/Markdown workarounds for recurring obstacles."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

from agent_tasker.database import SQLiteStateStore


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (cleaned[:48] or "playbook")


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

    def save_playbook(
        self,
        *,
        title: str,
        trigger_pattern: str,
        obstacle_type: str,
        workaround_steps: list[str],
        task_id: str | None = None,
    ) -> dict[str, Any]:
        slug = _slugify(f"{obstacle_type}-{trigger_pattern}")
        json_path = self.playbooks_dir / f"{slug}.json"
        md_path = self.playbooks_dir / f"{slug}.md"

        payload = {
            "slug": slug,
            "title": title,
            "trigger_pattern": trigger_pattern,
            "obstacle_type": obstacle_type,
            "workaround_steps": workaround_steps,
        }
        json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

        md_lines = [
            "---",
            f'title: "{title}"',
            f'trigger_pattern: "{trigger_pattern}"',
            f'obstacle_type: "{obstacle_type}"',
            "tags: [playbook, adaptive-fallback]",
            "---",
            "",
            f"# {title}",
            "",
            f"- **Trigger Pattern:** `{trigger_pattern}`",
            f"- **Obstacle Encountered:** `{obstacle_type}`",
            "- **Backlinks:** [[Index]] · [[Playbooks-Index]]",
            "",
            "## Proven Workaround Steps",
            "",
        ]
        for idx, step in enumerate(workaround_steps, start=1):
            md_lines.append(f"{idx}. {step}")

        md_path.write_text("\n".join(md_lines), encoding="utf-8")

        record = self.store.upsert_playbook(
            playbook_id=str(uuid4()),
            slug=slug,
            title=title,
            trigger_pattern=trigger_pattern,
            obstacle_type=obstacle_type,
            workaround_steps=workaround_steps,
            markdown_path=str(md_path),
            json_path=str(json_path),
        )
        self.store.add_log(
            level="INFO",
            event_type="PLAYBOOK_SAVED",
            message=f"Saved episodic playbook '{title}' ({slug}) for future reuse",
            task_id=task_id,
            worker_id="memory-store",
            metadata={"slug": slug, "json_path": str(json_path)},
        )
        return record

    def find_matching_playbooks(self, goal_or_url: str) -> list[dict[str, Any]]:
        lowered = goal_or_url.lower()
        terms = set(re.findall(r"[a-z0-9]{3,}", lowered))
        matches: list[dict[str, Any]] = []
        for pb in self.store.list_playbooks(limit=100):
            trig = pb["trigger_pattern"].lower()
            trig_terms = set(re.findall(r"[a-z0-9]{3,}", trig))
            if trig in lowered or len(terms & trig_terms) >= 2:
                matches.append(pb)
        return matches

    def list_playbooks(self) -> list[dict[str, Any]]:
        return self.store.list_playbooks(limit=100)
