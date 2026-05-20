from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from pipeline.stage_a_crm import ClientCRM
from pipeline.stage_b_evidence import ClientEvidence, EvidenceFact

logger = logging.getLogger(__name__)


# =========================
# Pydantic models
# =========================

Attribution = Literal["client_a", "client_b", "joint", "unclear", "conflict"]


class JointFact(BaseModel):
    value: str
    source_file: str
    attribution: Attribution
    confidence: Literal["high", "medium", "low"] | None = None
    conflict_note: str | None = None


class JointSynthesis(BaseModel):
    family_lifestyle: list[JointFact] = Field(default_factory=list)
    sensitivities: list[JointFact] = Field(default_factory=list)
    opportunities: list[JointFact] = Field(default_factory=list)
    sentiment_quotes: list[JointFact] = Field(default_factory=list)
    communication_preferences: list[JointFact] = Field(default_factory=list)
    deadlines: list[JointFact] = Field(default_factory=list)
    narrative_context: list[JointFact] = Field(default_factory=list)


# =========================
# Helpers
# =========================

def _load_prompt() -> str:
    prompt_path = Path(__file__).parent / "prompts" / "stage_c_joint.md"
    return prompt_path.read_text(encoding="utf-8")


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


def _evidence_to_dict(evidence: ClientEvidence) -> dict[str, Any]:
    return evidence.model_dump()


def _build_user_content(
    crm_a: ClientCRM,
    evidence_a: ClientEvidence,
    crm_b: ClientCRM,
    evidence_b: ClientEvidence,
) -> str:
    payload = {
        "client_a": {
            "profile_name": crm_a.profile.full_name,
            "evidence": _evidence_to_dict(evidence_a),
        },
        "client_b": {
            "profile_name": crm_b.profile.full_name,
            "evidence": _evidence_to_dict(evidence_b),
        },
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


# =========================
# Public API
# =========================

def synthesize_joint(
    crm_a: ClientCRM,
    evidence_a: ClientEvidence,
    crm_b: ClientCRM,
    evidence_b: ClientEvidence,
    llm_client: Any | None = None,
) -> JointSynthesis:
    """
    Produce a single JointSynthesis by attributing each fact from both clients
    to client_a, client_b, joint, unclear, or conflict.
    Single LLM call, structured output, no tools.
    """
    if llm_client is None:
        llm_client = _get_client()

    system_prompt = _load_prompt()
    user_content = _build_user_content(crm_a, evidence_a, crm_b, evidence_b)
    from pipeline._schema import strict_schema
    schema = strict_schema(JointSynthesis.model_json_schema())

    response = llm_client.responses.create(
        model=_get_model(),
        instructions=system_prompt,
        input=user_content,
        text={
            "format": {
                "type": "json_schema",
                "name": "JointSynthesis",
                "schema": schema,
                "strict": True,
            }
        },
    )

    raw = str(getattr(response, "output_text", "") or "")
    data = json.loads(raw)
    synthesis = JointSynthesis.model_validate(data)

    fact_counts = {
        category: len(getattr(synthesis, category))
        for category in JointSynthesis.model_fields
    }

    logger.info(
        "Stage C joint synthesis complete",
        extra={"factCounts": fact_counts},
    )

    return synthesis
