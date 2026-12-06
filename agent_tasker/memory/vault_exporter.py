"""Obsidian / VS Code compatible Markdown Vault Exporter with [[wiki-style]] backlinks."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from agent_tasker.schemas import utc_now_iso


def _safe_note_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-")
    return cleaned[:64] or "Note"


class MarkdownVaultExporter:
    """Exports verified research briefs, entity maps, and inbox digests to Obsidian-ready Markdown."""

    def __init__(self, vault_dir: str | Path = "./vault") -> None:
        self.vault_dir = Path(vault_dir)
        self.tasks_dir = self.vault_dir / "Tasks"
        self.entities_dir = self.vault_dir / "Entities"
        self.inbox_dir = self.vault_dir / "Inbox"
        for d in (self.vault_dir, self.tasks_dir, self.entities_dir, self.inbox_dir):
            d.mkdir(parents=True, exist_ok=True)

    def export_task_to_vault(
        self,
        task_data: dict[str, Any],
        *,
        verification_report: dict[str, Any] | None = None,
        playbooks: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        task_id = str(task_data["id"])
        short_id = task_id[:8]
        goal = str(task_data.get("goal", ""))
        summary = task_data.get("summary") or {}
        sources = list(summary.get("sources") or [])
        report_md = str(summary.get("report_markdown") or "")

        entity_links: list[str] = []
        created_files: list[str] = []

        # Export entity notes per referenced domain
        for url in sources[:12]:
            domain = urlparse(url).netloc.lower()
            if not domain:
                continue
            entity_note = f"Domain-{_safe_note_name(domain)}"
            if entity_note not in entity_links:
                entity_links.append(entity_note)
            entity_path = self.entities_dir / f"{entity_note}.md"
            entity_md = "\n".join(
                [
                    "---",
                    f'entity: "{domain}"',
                    f'updated: "{utc_now_iso()}"',
                    "tags: [entity, domain]",
                    "---",
                    "",
                    f"# Domain Entity: `{domain}`",
                    "",
                    f"- **Referenced In:** [[Task-{short_id}]] · [[Index]]",
                    f"- **Observed URL:** {url}",
                    "",
                ]
            )
            entity_path.write_text(entity_md, encoding="utf-8")
            created_files.append(str(entity_path))

        playbook_links = [f"Playbook-{_safe_note_name(pb['slug'])}" for pb in (playbooks or [])]
        backlinks = ["[[Index]]"] + [f"[[{e}]]" for e in entity_links] + [
            f"[[{p}]]" for p in playbook_links
        ]

        task_path = self.tasks_dir / f"Task-{short_id}.md"
        lines = [
            "---",
            f'task_id: "{task_id}"',
            f'status: "{task_data.get("status", "COMPLETED")}"',
            f'exported_at: "{utc_now_iso()}"',
            "tags: [agent-tasker, brief]",
            "---",
            "",
            f"# Task Brief `{short_id}`",
            "",
            f"**Goal:** {goal}",
            "",
            f"**Links & Backlinks:** {' · '.join(backlinks)}",
            "",
        ]
        if verification_report:
            lines.extend(
                [
                    "## Verifier Audit",
                    f"- **Status:** `{verification_report.get('status')}` (confidence `{verification_report.get('confidence')}`)",
                    f"- **Summary:** {verification_report.get('summary')}",
                    "",
                ]
            )
        lines.extend(["## Synthesized Findings", "", report_md, ""])
        if sources:
            lines.append("## Sources")
            for src in sources:
                dom = urlparse(src).netloc.lower()
                ent_link = f"[[Domain-{_safe_note_name(dom)}]]" if dom else ""
                lines.append(f"- {src} {ent_link}".rstrip())

        task_path.write_text("\n".join(lines), encoding="utf-8")
        created_files.insert(0, str(task_path))
        self._refresh_index()
        return {
            "task_note": str(task_path),
            "exported_files": created_files,
            "backlinks": backlinks,
        }

    def export_inbox_digest(
        self,
        *,
        slug: str,
        title: str,
        category: str,
        sha256: str,
        summary_text: str,
        organized_file_path: str,
    ) -> str:
        note_path = self.inbox_dir / f"Inbox-{_safe_note_name(slug)}.md"
        content = "\n".join(
            [
                "---",
                f'title: "{title}"',
                f'category: "{category}"',
                f'sha256: "{sha256}"',
                f'processed_at: "{utc_now_iso()}"',
                "tags: [inbox, auto-organized]",
                "---",
                "",
                f"# {title}",
                "",
                "- **Backlinks:** [[Index]] · [[Inbox-Digest]]",
                f"- **Organized File:** `{organized_file_path}`",
                f"- **SHA-256:** `{sha256}`",
                "",
                "## Summary",
                "",
                summary_text,
                "",
            ]
        )
        note_path.write_text(content, encoding="utf-8")
        self._refresh_index()
        return str(note_path)

    def _refresh_index(self) -> None:
        task_notes = sorted(p.stem for p in self.tasks_dir.glob("*.md"))
        entity_notes = sorted(p.stem for p in self.entities_dir.glob("*.md"))
        inbox_notes = sorted(p.stem for p in self.inbox_dir.glob("*.md"))
        lines = [
            "# Agent-Tasker Knowledge Vault [[Index]]",
            "",
            f"_Last updated: {utc_now_iso()}_",
            "",
            "## Task Briefs",
            *([f"- [[{n}]]" for n in task_notes] or ["- _(none yet)_"]),
            "",
            "## Entities & Domains",
            *([f"- [[{n}]]" for n in entity_notes] or ["- _(none yet)_"]),
            "",
            "## Inbox Digests",
            *([f"- [[{n}]]" for n in inbox_notes] or ["- _(none yet)_"]),
            "",
        ]
        (self.vault_dir / "Index.md").write_text("\n".join(lines), encoding="utf-8")

    def list_vault_files(self) -> list[dict[str, Any]]:
        files: list[dict[str, Any]] = []
        for path in sorted(self.vault_dir.rglob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
            rel = str(path.relative_to(self.vault_dir))
            text = path.read_text(encoding="utf-8")
            backlinks = sorted(set(re.findall(r"\[\[([^\]]+)\]\]", text)))
            files.append(
                {
                    "relative_path": rel,
                    "full_path": str(path),
                    "backlinks": backlinks,
                    "preview": text[:900],
                    "size_bytes": len(text.encode("utf-8")),
                }
            )
        return files
