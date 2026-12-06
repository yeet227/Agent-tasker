"""Watched inbox/ folder daemon that summarizes, renames, categorizes, and indexes PDFs & logs."""

from __future__ import annotations

import hashlib
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from pypdf import PdfReader

from agent_tasker.database import SQLiteStateStore
from agent_tasker.memory.knowledge_graph import LocalVectorKnowledgeGraph
from agent_tasker.memory.vault_exporter import MarkdownVaultExporter


def _clean_slug(filename: str) -> str:
    stem = Path(filename).stem
    cleaned = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")
    return (cleaned[:40] or "document")


def _classify_file(path: Path, text: str) -> str:
    ext = path.suffix.lower()
    lowered = f"{path.name} {text[:800]}".lower()
    if ext == ".pdf":
        return "pdfs"
    if ext == ".log" or any(kw in lowered for kw in ("error", "exception", "traceback", "warn", "pnputil", "winget")):
        return "logs"
    return "notes"


class InboxFolderWatcher:
    """Monitors inbox/ for dropped PDFs, logs, and notes, organizing them into inbox/processed/ & vault/."""

    SUPPORTED_EXTENSIONS = {".pdf", ".log", ".txt", ".md", ".json"}

    def __init__(
        self,
        *,
        inbox_dir: str | Path = "./inbox",
        store: SQLiteStateStore,
        knowledge_graph: LocalVectorKnowledgeGraph,
        vault_exporter: MarkdownVaultExporter,
    ) -> None:
        self.inbox_dir = Path(inbox_dir)
        self.processed_dir = self.inbox_dir / "processed"
        for sub in ("pdfs", "logs", "notes"):
            (self.processed_dir / sub).mkdir(parents=True, exist_ok=True)
        self.store = store
        self.knowledge_graph = knowledge_graph
        self.vault_exporter = vault_exporter

    def _extract_text(self, file_path: Path) -> str:
        if file_path.suffix.lower() == ".pdf":
            reader = PdfReader(str(file_path))
            pages = [(p.extract_text() or "").strip() for p in reader.pages[:15]]
            return "\n\n".join(p for p in pages if p) or "(Empty PDF)"
        return file_path.read_text(encoding="utf-8", errors="replace")

    def _summarize_text(self, filename: str, category: str, text: str) -> str:
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if category == "logs":
            errors = [ln for ln in lines if any(k in ln.lower() for k in ("error", "fail", "warn", "critical"))]
            sample = "\n".join(f"- `{e[:160]}`" for e in (errors or lines)[:5])
            return (
                f"Auto-analyzed log `{filename}` ({len(lines)} lines, "
                f"{len(errors)} warning/error line(s)).\n\n### Key Lines\n{sample}"
            )
        excerpt = " ".join(lines)[:480]
        return f"Auto-summarized `{filename}` ({len(lines)} non-empty lines):\n\n> {excerpt}"

    def drop_sample_file(self, filename: str, content: bytes | str) -> Path:
        self.inbox_dir.mkdir(parents=True, exist_ok=True)
        target = self.inbox_dir / Path(filename).name
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
        return target

    def scan_and_process_once(self) -> list[dict[str, Any]]:
        self.inbox_dir.mkdir(parents=True, exist_ok=True)
        processed_records: list[dict[str, Any]] = []

        for entry in sorted(self.inbox_dir.iterdir()):
            if not entry.is_file():
                continue
            if entry.suffix.lower() not in self.SUPPORTED_EXTENSIONS:
                continue
            if entry.name.endswith(".summary.md"):
                continue

            raw_bytes = entry.read_bytes()
            sha256 = hashlib.sha256(raw_bytes).hexdigest()
            text = self._extract_text(entry)
            category = _classify_file(entry, text)
            summary = self._summarize_text(entry.name, category, text)

            date_prefix = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            slug = _clean_slug(entry.name)
            dest_name = f"{date_prefix}_{category}_{slug}_{sha256[:6]}{entry.suffix.lower()}"
            dest_path = self.processed_dir / category / dest_name
            shutil.move(str(entry), str(dest_path))

            summary_md_path = dest_path.with_suffix(dest_path.suffix + ".summary.md")
            summary_md_path.write_text(
                f"# Inbox Summary: `{entry.name}`\n\n"
                f"- **Category:** `{category}`\n"
                f"- **SHA-256:** `{sha256}`\n"
                f"- **Archived Path:** `{dest_path}`\n\n"
                f"{summary}\n",
                encoding="utf-8",
            )

            vault_note = self.vault_exporter.export_inbox_digest(
                slug=f"{date_prefix}-{slug}-{sha256[:6]}",
                title=f"Inbox: {entry.name}",
                category=category,
                sha256=sha256,
                summary_text=summary,
                organized_file_path=str(dest_path),
            )

            self.knowledge_graph.add_document(
                title=f"Inbox: {entry.name}",
                content=f"{summary}\n\n{text[:2000]}",
                source_url=f"inbox://{dest_path.name}",
                doc_type=f"INBOX_{category.upper()}",
                strategy="inbox_watcher",
                task_id="inbox-watcher",
                metadata={"sha256": sha256, "vault_note": vault_note},
            )

            record = self.store.add_inbox_item(
                item_id=str(uuid4()),
                original_filename=entry.name,
                organized_path=str(dest_path),
                summary_markdown_path=str(summary_md_path),
                category=category,
                sha256=sha256,
                summary_excerpt=summary[:400],
            )
            self.store.add_log(
                level="INFO",
                event_type="INBOX_FILE_ORGANIZED",
                message=f"Processed '{entry.name}' -> '{dest_path}' (category={category})",
                worker_id="inbox-watcher",
                metadata={"sha256": sha256, "vault_note": vault_note},
            )
            processed_records.append(record)

        return processed_records
