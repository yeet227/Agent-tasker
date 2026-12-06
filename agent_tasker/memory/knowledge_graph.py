"""Persistent Local Vector Knowledge Graph backed by SQLite + deterministic 256-dim embeddings."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

from agent_tasker.database import SQLiteStateStore
from agent_tasker.guardrails.governor import SecretCredentialProxy
from agent_tasker.schemas import utc_now_iso

_EMBED_DIM = 256


def compute_embedding(text: str) -> list[float]:
    """
    Deterministic, zero-dependency 256-dimensional L2-normalized semantic embedding
    combining word unigrams, word bigrams, and character trigrams via signed feature hashing.
    """
    vec = [0.0] * _EMBED_DIM
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    features: list[str] = list(tokens)
    features.extend(f"{tokens[i]}_{tokens[i + 1]}" for i in range(len(tokens) - 1))
    for tok in tokens:
        if len(tok) >= 4:
            features.extend(tok[i : i + 3] for i in range(len(tok) - 2))

    for feat in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "little") % _EMBED_DIM
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [round(v / norm, 6) for v in vec]
    return vec


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b))


def extract_entities(text: str, source_url: str = "") -> list[str]:
    entities: list[str] = []
    parsed = urlparse(source_url)
    if parsed.netloc:
        entities.append(parsed.netloc.lower())
    # Capture CamelCase / Uppercase acronyms / technical tools
    for match in re.findall(
        r"\b(?:[A-Z][a-zA-Z0-9]{2,}|[A-Z]{2,6}|winget|choco|pnputil|robots\.txt|Windows 10|Windows 11)\b",
        text,
    ):
        if match not in entities:
            entities.append(match)
        if len(entities) >= 10:
            break
    return entities


class LocalVectorKnowledgeGraph:
    """Persists document embeddings and entity-relationship triples across sessions."""

    def __init__(
        self,
        *,
        store: SQLiteStateStore,
        index_dir: str | Path = "./data/vector_index",
    ) -> None:
        self.store = store
        self.index_dir = Path(index_dir)
        self.index_dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.index_dir / "index_manifest.json"
        self._lock = threading.Lock()

    def add_document(
        self,
        *,
        title: str,
        content: str,
        source_url: str,
        doc_type: str = "HTML",
        strategy: str = "general",
        task_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        safe_title = SecretCredentialProxy.redact_secrets(str(title or ""))
        safe_content = SecretCredentialProxy.redact_secrets(str(content or ""))[:3500]
        safe_url = SecretCredentialProxy.redact_secrets(str(source_url or ""))

        combined = f"{safe_title}\n{safe_url}\n{safe_content[:3000]}"
        embedding = compute_embedding(combined)
        entities = extract_entities(combined, source_url=safe_url)

        meta = dict(metadata or {})
        meta["entities"] = entities

        canonical_id = self.store.add_kg_document(
            doc_id=str(uuid4()),
            task_id=task_id,
            source_url=safe_url,
            title=safe_title,
            content=safe_content,
            doc_type=doc_type,
            strategy=strategy,
            embedding=embedding,
            metadata=meta,
        )

        # Persist deduplicated cross-session entity relationships
        root_entity = urlparse(safe_url).netloc.lower() or safe_title[:48]
        for ent in entities:
            if ent != root_entity:
                self.store.add_kg_relationship(
                    rel_id=str(uuid4()),
                    source_entity=root_entity,
                    relation_type="REFERENCES",
                    target_entity=ent,
                    weight=1.0,
                    task_id=task_id,
                )

        self._write_manifest()
        return {
            "doc_id": canonical_id,
            "title": safe_title,
            "source_url": safe_url,
            "entities": entities,
        }

    def add_link_relationships(
        self,
        *,
        edges: list[dict[str, str]],
        task_id: str | None = None,
    ) -> int:
        added = 0
        for edge in edges[:40]:
            src = urlparse(edge.get("source", "")).netloc or edge.get("source", "")
            tgt = urlparse(edge.get("target", "")).netloc or edge.get("target", "")
            if src and tgt and src != tgt:
                self.store.add_kg_relationship(
                    rel_id=str(uuid4()),
                    source_entity=src.lower(),
                    relation_type=f"LINKS_{edge.get('relation', 'external').upper()}",
                    target_entity=tgt.lower(),
                    weight=1.0,
                    task_id=task_id,
                )
                added += 1
        return added

    def semantic_search(self, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        q_vec = compute_embedding(query)
        q_terms = set(re.findall(r"[a-z0-9]{2,}", query.lower()))
        docs = self.store.list_kg_documents(limit=500)

        scored: list[dict[str, Any]] = []
        for doc in docs:
            vec_sim = cosine_similarity(q_vec, doc.get("embedding", []))
            haystack = f"{doc['title']} {doc['content']} {doc['source_url']}".lower()
            lexical_hits = sum(1 for t in q_terms if t in haystack)
            lexical_bonus = (lexical_hits / max(len(q_terms), 1)) * 0.35
            score = round(min(1.0, max(0.0, vec_sim + lexical_bonus)), 4)
            if score > 0.08 or lexical_hits > 0:
                scored.append(
                    {
                        "doc_id": doc["id"],
                        "task_id": doc["task_id"],
                        "title": doc["title"],
                        "source_url": doc["source_url"],
                        "doc_type": doc["doc_type"],
                        "strategy": doc["strategy"],
                        "score": score,
                        "excerpt": doc["content"][:400],
                        "entities": doc.get("metadata", {}).get("entities", []),
                        "created_at": doc["created_at"],
                    }
                )

        scored.sort(key=lambda d: d["score"], reverse=True)
        return scored[:top_k]

    def get_graph_overview(self) -> dict[str, Any]:
        docs = self.store.list_kg_documents(limit=15)
        rels = self.store.list_kg_relationships(limit=50)
        return {
            "total_documents": self.store.count_kg_documents(),
            "total_relationships": self.store.count_kg_relationships(),
            "recent_documents": [
                {
                    "doc_id": d["id"],
                    "title": d["title"],
                    "source_url": d["source_url"],
                    "strategy": d["strategy"],
                    "entities": d.get("metadata", {}).get("entities", []),
                    "created_at": d["created_at"],
                }
                for d in docs
            ],
            "relationships": rels,
        }

    def _write_manifest(self) -> None:
        doc_count = self.store.count_kg_documents()
        payload = json.dumps(
            {
                "index_backend": "sqlite-vector-256d",
                "document_count": doc_count,
                "updated_at": utc_now_iso(),
            },
            indent=2,
        )
        with self._lock:
            self.index_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = self.manifest_path.with_name(f".{self.manifest_path.name}.tmp.{uuid4().hex[:8]}")
            try:
                tmp_path.write_text(payload, encoding="utf-8")
                os.replace(tmp_path, self.manifest_path)
            except Exception:
                if tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
                raise
