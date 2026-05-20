from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

TOKEN_BUDGET = 100_000
_APPROX_CHARS_PER_TOKEN = 4

SECOND_CLIENT_PREFIX = "second_client_"
_CRM_BASE_FILENAMES = {"client_info.md", "client_plan.md", "client_info.json", "client_plan.json"}
CRM_FILENAMES = _CRM_BASE_FILENAMES | {
    f"{SECOND_CLIENT_PREFIX}{name}" for name in _CRM_BASE_FILENAMES
}
EVIDENCE_EXTENSIONS = {".md", ".txt"}


# =========================
# Pydantic models
# =========================

class EvidenceFact(BaseModel):
    value: str
    source_file: str
    confidence: Literal["high", "medium", "low"] | None = None


class ClientEvidence(BaseModel):
    family_lifestyle: list[EvidenceFact] = Field(default_factory=list)
    sensitivities: list[EvidenceFact] = Field(default_factory=list)
    opportunities: list[EvidenceFact] = Field(default_factory=list)
    sentiment_quotes: list[EvidenceFact] = Field(default_factory=list)
    communication_preferences: list[EvidenceFact] = Field(default_factory=list)
    deadlines: list[EvidenceFact] = Field(default_factory=list)
    narrative_context: list[EvidenceFact] = Field(default_factory=list)


def _total_fact_count(evidence: ClientEvidence) -> int:
    return (
        len(evidence.family_lifestyle)
        + len(evidence.sensitivities)
        + len(evidence.opportunities)
        + len(evidence.sentiment_quotes)
        + len(evidence.communication_preferences)
        + len(evidence.deadlines)
        + len(evidence.narrative_context)
    )


# =========================
# File collection
# =========================

def _is_crm_file(path: Path) -> bool:
    return path.name.lower() in CRM_FILENAMES


def _is_template_file(path: Path) -> bool:
    return path.name.lower() == "template.html"


def _collect_evidence_files(
    markdown_dir: Path,
    client_label: str,
) -> list[Path]:
    is_second = client_label == "second_client"

    files: list[Path] = []
    for path in sorted(markdown_dir.iterdir()):
        if not path.is_file():
            continue
        if path.suffix.lower() not in EVIDENCE_EXTENSIONS:
            continue
        if _is_crm_file(path):
            continue
        if _is_template_file(path):
            continue

        name = path.name
        if is_second:
            if not name.startswith(SECOND_CLIENT_PREFIX):
                continue
        else:
            if name.startswith(SECOND_CLIENT_PREFIX):
                continue

        files.append(path)

    return files


def _concat_files(files: list[Path]) -> str:
    parts: list[str] = []
    for path in files:
        content = path.read_text(encoding="utf-8", errors="replace")
        parts.append(f"=== FILE: {path.name} ===\n{content}\n")
    return "\n".join(parts)


# =========================
# LLM call
# =========================

def _load_prompt() -> str:
    prompt_path = Path(__file__).parent / "prompts" / "stage_b_evidence.md"
    return prompt_path.read_text(encoding="utf-8")


def _build_schema() -> dict[str, Any]:
    from pipeline._schema import strict_schema
    return strict_schema(ClientEvidence.model_json_schema())


def _call_llm(system_prompt: str, user_content: str, llm_client: Any) -> ClientEvidence:
    schema = _build_schema()

    response = llm_client.responses.create(
        model=_get_model(),
        instructions=system_prompt,
        input=user_content,
        text={
            "format": {
                "type": "json_schema",
                "name": "ClientEvidence",
                "schema": schema,
                "strict": True,
            }
        },
    )

    raw = str(getattr(response, "output_text", "") or "")
    data = json.loads(raw)
    return ClientEvidence.model_validate(data)


def _get_model() -> str:
    import os
    return os.getenv("AZURE_OPENAI_DEPLOYMENT") or "gpt-4.1"


def _get_client() -> Any:
    import os
    from openai import OpenAI
    return OpenAI(
        base_url=os.getenv(
            "AZURE_OPENAI_ENDPOINT",
            "https://fh-openai-std-resource.services.ai.azure.com/openai/v1/",
        ),
        api_key=os.getenv("AZURE_OPENAI_API_KEY") or os.getenv("API_KEY_PRIVATE_AI") or "",
    )


def _merge_evidence(parts: list[ClientEvidence]) -> ClientEvidence:
    merged = ClientEvidence()
    for part in parts:
        merged.family_lifestyle.extend(part.family_lifestyle)
        merged.sensitivities.extend(part.sensitivities)
        merged.opportunities.extend(part.opportunities)
        merged.sentiment_quotes.extend(part.sentiment_quotes)
        merged.communication_preferences.extend(part.communication_preferences)
        merged.deadlines.extend(part.deadlines)
        merged.narrative_context.extend(part.narrative_context)
    return merged


# =========================
# Public API
# =========================

def extract_evidence(
    markdown_dir: Path,
    client_label: str,
    llm_client: Any | None = None,
) -> ClientEvidence:
    """
    Extract structured evidence facts from non-CRM Markdown files.
    Uses a single LLM call when content fits within TOKEN_BUDGET,
    otherwise falls back to per-file extraction and merges results.
    """
    if llm_client is None:
        llm_client = _get_client()

    files = _collect_evidence_files(markdown_dir, client_label)

    if not files:
        logger.info(
            "No evidence files found for client",
            extra={"clientLabel": client_label},
        )
        return ClientEvidence()

    system_prompt = _load_prompt()
    concatenated = _concat_files(files)
    approx_tokens = len(concatenated) // _APPROX_CHARS_PER_TOKEN

    if approx_tokens <= TOKEN_BUDGET:
        logger.info(
            "Stage B: single-call evidence extraction",
            extra={
                "clientLabel": client_label,
                "fileCount": len(files),
                "approxTokens": approx_tokens,
            },
        )
        evidence = _call_llm(system_prompt, concatenated, llm_client)
    else:
        logger.info(
            "Stage B: per-file evidence extraction (budget exceeded)",
            extra={
                "clientLabel": client_label,
                "fileCount": len(files),
                "approxTokens": approx_tokens,
                "budget": TOKEN_BUDGET,
            },
        )
        parts: list[ClientEvidence] = []
        for path in files:
            content = path.read_text(encoding="utf-8", errors="replace")
            user_content = f"=== FILE: {path.name} ===\n{content}"
            try:
                part = _call_llm(system_prompt, user_content, llm_client)
                parts.append(part)
            except Exception as exc:
                logger.warning(
                    "Stage B: per-file extraction failed",
                    extra={"file": path.name, "error": str(exc)},
                )

        evidence = _merge_evidence(parts)

    fact_counts = {
        "family_lifestyle": len(evidence.family_lifestyle),
        "sensitivities": len(evidence.sensitivities),
        "opportunities": len(evidence.opportunities),
        "sentiment_quotes": len(evidence.sentiment_quotes),
        "communication_preferences": len(evidence.communication_preferences),
        "deadlines": len(evidence.deadlines),
        "narrative_context": len(evidence.narrative_context),
    }

    logger.info(
        "Stage B evidence extraction complete",
        extra={"clientLabel": client_label, "factCounts": fact_counts},
    )

    return evidence
