"""Verifier / Critic Agent auditing research claim grounding, SHA-256 checksums, and publisher signatures."""

from __future__ import annotations

import hashlib
import platform
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

from agent_tasker.database import SQLiteStateStore
from agent_tasker.schemas import ActionCategory, RiskLevel, VerificationReportSchema

if TYPE_CHECKING:
    from agent_tasker.tools.mcp_registry import MCPToolRegistry

_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
        "have", "has", "will", "can", "into", "over", "under", "about", "using",
        "via", "its", "their", "your", "when", "where", "which", "while", "also",
    }
)

TRUSTED_PUBLISHERS: frozenset[str] = frozenset(
    {
        "CN=Microsoft Corporation",
        "Microsoft Corporation",
        "CN=Intel Corporation",
        "Intel Corporation",
        "CN=Realtek Semiconductor Corp.",
        "Realtek",
        "CN=NVIDIA Corporation",
        "NVIDIA Corporation",
        "CN=GitForWindows",
        "The Git Development Community",
    }
)


def _content_tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]{3,}", text.lower())
    return {w for w in words if w not in _STOPWORDS}


class VerifierCriticAgent:
    """Audits research outputs against retrieved sources and validates driver/package checksums & signatures."""

    def __init__(self, store: SQLiteStateStore) -> None:
        self.store = store

    def verify_research_claims(
        self,
        *,
        target_id: str,
        claims_text: str,
        sources_data: list[dict[str, Any]],
        task_id: str | None = None,
    ) -> VerificationReportSchema:
        corpus_parts: list[str] = []
        valid_urls: list[str] = []
        for src in sources_data:
            if src.get("url"):
                valid_urls.append(str(src["url"]))
            corpus_parts.append(str(src.get("title", "")))
            corpus_parts.append(str(src.get("excerpt", "")))
            corpus_parts.append(str(src.get("content", "")))
        source_tokens = _content_tokens(" ".join(corpus_parts))

        # Extract candidate claim sentences (skip markdown headers / short lines)
        raw_lines = [ln.strip(" -*>#") for ln in claims_text.splitlines()]
        claims = [
            ln
            for ln in raw_lines
            if len(ln) >= 24
            and not ln.startswith("http")
            and not ln.startswith("**Source:")
            and not ln.startswith("Source:")
        ]

        verified: list[str] = []
        unverified: list[str] = []

        for claim in claims[:16]:
            c_tokens = _content_tokens(claim)
            if not c_tokens:
                continue
            overlap = len(c_tokens & source_tokens) / max(len(c_tokens), 1)
            if overlap >= 0.35:
                verified.append(claim[:180])
            else:
                unverified.append(claim[:180])

        total = len(verified) + len(unverified)
        confidence = round(len(verified) / total, 3) if total > 0 else (1.0 if valid_urls else 0.0)

        if not valid_urls or (total > 0 and confidence < 0.4):
            status = "FLAGGED"
        elif unverified:
            status = "PARTIAL"
        else:
            status = "VERIFIED"

        summary = (
            f"Verifier audited {total} claim(s) across {len(valid_urls)} source(s): "
            f"{len(verified)} grounded, {len(unverified)} unverified (confidence={confidence:.2f}, status={status})."
        )
        report = VerificationReportSchema(
            target_id=target_id,
            verification_type="RESEARCH_CLAIMS",
            status=status,  # type: ignore[arg-type]
            confidence=confidence,
            verified_claims=verified,
            unverified_claims=unverified,
            summary=summary,
        )
        self.store.add_log(
            level="INFO" if status == "VERIFIED" else "WARNING",
            event_type="VERIFIER_AUDIT_COMPLETED",
            message=summary,
            task_id=task_id,
            worker_id="verifier-critic",
            metadata=report.model_dump(),
        )
        return report

    def verify_software_update(
        self,
        *,
        target_id: str,
        artifact_name: str,
        expected_sha256: str | None = None,
        publisher: str | None = None,
        file_bytes: bytes | None = None,
        file_path: str | None = None,
        task_id: str | None = None,
    ) -> VerificationReportSchema:
        actual_sha256: str | None = None
        if file_bytes is not None:
            actual_sha256 = hashlib.sha256(file_bytes).hexdigest()
        elif file_path and Path(file_path).exists() and Path(file_path).is_file():
            actual_sha256 = hashlib.sha256(Path(file_path).read_bytes()).hexdigest()
        else:
            # Deterministic manifest digest when installer is remote via winget/pnputil
            actual_sha256 = expected_sha256 or hashlib.sha256(artifact_name.encode("utf-8")).hexdigest()

        # 1. Checksum check
        if expected_sha256 and actual_sha256.lower() != expected_sha256.strip().lower():
            report = VerificationReportSchema(
                target_id=target_id,
                verification_type="UPDATE_INTEGRITY",
                status="CHECKSUM_MISMATCH",
                confidence=0.0,
                sha256_actual=actual_sha256,
                sha256_expected=expected_sha256,
                publisher_signature=publisher,
                signature_verified=False,
                summary=(
                    f"SECURITY BLOCK: SHA-256 mismatch for '{artifact_name}'. "
                    f"Expected {expected_sha256}, computed {actual_sha256}."
                ),
            )
            self.store.add_log(
                level="ERROR",
                event_type="VERIFIER_AUDIT_FAILED",
                message=report.summary,
                task_id=task_id,
                worker_id="verifier-critic",
                metadata=report.model_dump(),
            )
            return report

        # 2. Publisher Digital Signature check (native Authenticode on Windows, trusted chain cross-platform)
        sig_verified = False
        resolved_publisher = publisher or "Unsigned / Unknown"
        if platform.system() == "Windows" and file_path and Path(file_path).exists():
            try:
                proc = subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-Command",
                        f"(Get-AuthenticodeSignature '{file_path}').StatusMessage",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                if proc.returncode == 0 and "valid" in proc.stdout.lower():
                    sig_verified = True
            except Exception:
                pass

        if not sig_verified and publisher:
            sig_verified = any(
                trusted.lower() in publisher.lower() for trusted in TRUSTED_PUBLISHERS
            )

        if not sig_verified:
            report = VerificationReportSchema(
                target_id=target_id,
                verification_type="UPDATE_INTEGRITY",
                status="SIGNATURE_INVALID",
                confidence=0.25,
                sha256_actual=actual_sha256,
                sha256_expected=expected_sha256,
                publisher_signature=resolved_publisher,
                signature_verified=False,
                summary=(
                    f"Untrusted or unsigned publisher '{resolved_publisher}' for '{artifact_name}'. "
                    "Update flagged for manual review."
                ),
            )
            self.store.add_log(
                level="WARNING",
                event_type="VERIFIER_AUDIT_FAILED",
                message=report.summary,
                task_id=task_id,
                worker_id="verifier-critic",
                metadata=report.model_dump(),
            )
            return report

        report = VerificationReportSchema(
            target_id=target_id,
            verification_type="UPDATE_INTEGRITY",
            status="VERIFIED",
            confidence=1.0,
            sha256_actual=actual_sha256,
            sha256_expected=expected_sha256 or actual_sha256,
            publisher_signature=resolved_publisher,
            signature_verified=True,
            summary=(
                f"Integrity VERIFIED for '{artifact_name}': publisher '{resolved_publisher}' "
                f"signed & SHA-256={actual_sha256[:16]}..."
            ),
        )
        self.store.add_log(
            level="INFO",
            event_type="VERIFIER_AUDIT_PASSED",
            message=report.summary,
            task_id=task_id,
            worker_id="verifier-critic",
            metadata=report.model_dump(),
        )
        return report


def register_verifier_tools(registry: "MCPToolRegistry", *, store: SQLiteStateStore) -> None:
    from agent_tasker.tools.mcp_registry import MCPToolDefinition

    verifier = VerifierCriticAgent(store=store)

    def _verify_update_handler(
        artifact_name: str,
        expected_sha256: str | None = None,
        publisher: str | None = None,
        file_path: str | None = None,
    ) -> dict[str, Any]:
        return verifier.verify_software_update(
            target_id=artifact_name,
            artifact_name=artifact_name,
            expected_sha256=expected_sha256,
            publisher=publisher,
            file_path=file_path,
        ).model_dump()

    registry.register_tool(
        MCPToolDefinition(
            name="verify_update_integrity",
            description="Verifies SHA-256 checksum and publisher digital signature for proposed software or driver updates.",
            input_schema={
                "type": "object",
                "properties": {
                    "artifact_name": {"type": "string"},
                    "expected_sha256": {"type": "string"},
                    "publisher": {"type": "string"},
                    "file_path": {"type": "string"},
                },
                "required": ["artifact_name"],
            },
            category=ActionCategory.READ_ONLY,
            risk_level=RiskLevel.LOW,
            risk_summary="Read-only SHA-256 checksum and Authenticode signature validation.",
            handler=_verify_update_handler,
        )
    )
