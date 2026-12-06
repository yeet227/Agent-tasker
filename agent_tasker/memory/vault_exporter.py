"""Obsidian / VS Code compatible Markdown Vault Exporter with [[wiki-style]] backlinks."""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from agent_tasker.guardrails.governor import SecretCredentialProxy
from agent_tasker.schemas import utc_now_iso

_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def _safe_note_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(name or "")).strip("-.")
    stem = (cleaned[:64] or "Note").strip("-.") or "Note"
    if stem.split(".")[0].upper() in _WINDOWS_RESERVED_NAMES:
        stem = f"Note-{stem}"
    return stem[:64]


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


class MarkdownVaultExporter:
    """Exports verified research briefs, entity maps, and inbox digests to Obsidian-ready Markdown."""

    def __init__(self, vault_dir: str | Path = "./vault") -> None:
        self.vault_dir = Path(vault_dir)
        self.tasks_dir = self.vault_dir / "Tasks"
        self.entities_dir = self.vault_dir / "Entities"
        self.inbox_dir = self.vault_dir / "Inbox"
        self._lock = threading.RLock()
        self._ensure_dirs()

    def _ensure_dirs(self) -> None:
        for d in (self.vault_dir, self.tasks_dir, self.entities_dir, self.inbox_dir):
            d.mkdir(parents=True, exist_ok=True)

    def _merge_entity_note(self, entity_path: Path, *, domain: str, task_note_ref: str, url: str) -> None:
        task_refs: list[str] = []
        observed_urls: list[str] = []
        if entity_path.exists():
            existing_text = entity_path.read_text(encoding="utf-8", errors="replace")
            for match in re.findall(r"\[\[(Task-[A-Za-z0-9._-]+)\]\]", existing_text):
                if match not in task_refs:
                    task_refs.append(match)
            for ln in existing_text.splitlines():
                stripped = ln.strip()
                if "**Observed URL:**" in stripped:
                    obs = stripped.split("**Observed URL:**", 1)[1].strip()
                    if obs and obs not in observed_urls:
                        observed_urls.append(obs)

        if task_note_ref not in task_refs:
            task_refs.append(task_note_ref)
        safe_url = SecretCredentialProxy.redact_secrets(url)
        if safe_url and safe_url not in observed_urls:
            observed_urls.append(safe_url)

        referenced_line = " · ".join(f"[[{t}]]" for t in task_refs) + " · [[Index]]"
        entity_lines = [
            "---",
            f"entity: {json.dumps(domain)}",
            f"updated: {json.dumps(utc_now_iso())}",
            "tags: [entity, domain]",
            "---",
            "",
            f"# Domain Entity: `{domain}`",
            "",
            f"- **Referenced In:** {referenced_line}",
        ]
        for obs in observed_urls[:25]:
            entity_lines.append(f"- **Observed URL:** {obs}")
        entity_lines.append("")
        _atomic_write_text(entity_path, "\n".join(entity_lines))

    def export_task_to_vault(
        self,
        task_data: dict[str, Any],
        *,
        verification_report: dict[str, Any] | None = None,
        playbooks: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        task_id = str(task_data["id"])
        short_id = task_id[:8]
        goal = SecretCredentialProxy.redact_secrets(str(task_data.get("goal", "")))
        summary = task_data.get("summary") or {}
        sources = [SecretCredentialProxy.redact_secrets(str(u)) for u in (summary.get("sources") or [])]
        report_md = SecretCredentialProxy.redact_secrets(str(summary.get("report_markdown") or ""))

        entity_links: list[str] = []
        created_files: list[str] = []
        task_note_ref = f"Task-{short_id}"

        with self._lock:
            self._ensure_dirs()
            # Export/merge entity notes per referenced domain preserving prior task links
            for url in sources[:12]:
                domain = urlparse(url).netloc.lower()
                if not domain:
                    continue
                entity_note = f"Domain-{_safe_note_name(domain)}"
                if entity_note not in entity_links:
                    entity_links.append(entity_note)
                entity_path = self.entities_dir / f"{entity_note}.md"
                self._merge_entity_note(
                    entity_path,
                    domain=domain,
                    task_note_ref=task_note_ref,
                    url=url,
                )
                created_files.append(str(entity_path))

            playbook_links = [f"Playbook-{_safe_note_name(pb['slug'])}" for pb in (playbooks or [])]
            backlinks = (
                ["[[Index]]"]
                + [f"[[{e}]]" for e in entity_links]
                + [f"[[{p}]]" for p in playbook_links]
            )

            task_path = self.tasks_dir / f"{task_note_ref}.md"
            lines = [
                "---",
                f"task_id: {json.dumps(task_id)}",
                f"status: {json.dumps(str(task_data.get('status', 'COMPLETED')))}",
                f"exported_at: {json.dumps(utc_now_iso())}",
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
                        f"- **Summary:** {SecretCredentialProxy.redact_secrets(str(verification_report.get('summary', '')))}",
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

            _atomic_write_text(task_path, "\n".join(lines))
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
        safe_title = SecretCredentialProxy.redact_secrets(title)
        safe_summary = SecretCredentialProxy.redact_secrets(summary_text)
        note_path = self.inbox_dir / f"Inbox-{_safe_note_name(slug)}.md"
        content = "\n".join(
            [
                "---",
                f"title: {json.dumps(safe_title)}",
                f"category: {json.dumps(category)}",
                f"sha256: {json.dumps(sha256)}",
                f"processed_at: {json.dumps(utc_now_iso())}",
                "tags: [inbox, auto-organized]",
                "---",
                "",
                f"# {safe_title}",
                "",
                "- **Backlinks:** [[Index]] · [[Inbox-Digest]]",
                f"- **Organized File:** `{organized_file_path}`",
                f"- **SHA-256:** `{sha256}`",
                "",
                "## Summary",
                "",
                safe_summary,
                "",
            ]
        )
        with self._lock:
            self._ensure_dirs()
            _atomic_write_text(note_path, content)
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
        _atomic_write_text(self.vault_dir / "Index.md", "\n".join(lines))

    def list_vault_files(self) -> list[dict[str, Any]]:
        with self._lock:
            self._ensure_dirs()
            files: list[dict[str, Any]] = []
            for path in sorted(
                self.vault_dir.rglob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True
            ):
                rel = str(path.relative_to(self.vault_dir))
                text = path.read_text(encoding="utf-8", errors="replace")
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
