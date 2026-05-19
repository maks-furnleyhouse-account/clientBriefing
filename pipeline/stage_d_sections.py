from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from pipeline.stage_a_crm import ClientCRM
from pipeline.stage_b_evidence import ClientEvidence
from pipeline.stage_c_joint import JointSynthesis

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).parent / "prompts" / "stage_d"


# =========================
# Fact slice helpers
# =========================

def _crm_slice(crm: ClientCRM) -> dict[str, Any]:
    return crm.model_dump(exclude={"raw_client_info", "raw_client_plan"})


def _evidence_slice(evidence: ClientEvidence) -> dict[str, Any]:
    return evidence.model_dump()


def _joint_slice(joint: JointSynthesis | None) -> dict[str, Any]:
    if joint is None:
        return {}
    return joint.model_dump()


def _fact_slice_profile(
    crm_a: ClientCRM,
    evidence_a: ClientEvidence,
    crm_b: ClientCRM | None,
    evidence_b: ClientEvidence | None,
    joint: JointSynthesis | None,
    is_joint: bool,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"crm_a": _crm_slice(crm_a)}
    if is_joint and crm_b:
        payload["crm_b"] = _crm_slice(crm_b)
    return payload


def _fact_slice_crm_only(
    crm_a: ClientCRM,
    evidence_a: ClientEvidence,
    crm_b: ClientCRM | None,
    evidence_b: ClientEvidence | None,
    joint: JointSynthesis | None,
    is_joint: bool,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"crm_a": _crm_slice(crm_a)}
    if is_joint and crm_b:
        payload["crm_b"] = _crm_slice(crm_b)
    return payload


def _fact_slice_narrative(
    crm_a: ClientCRM,
    evidence_a: ClientEvidence,
    crm_b: ClientCRM | None,
    evidence_b: ClientEvidence | None,
    joint: JointSynthesis | None,
    is_joint: bool,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "crm_a": _crm_slice(crm_a),
        "evidence_a": _evidence_slice(evidence_a),
    }
    if is_joint:
        if crm_b:
            payload["crm_b"] = _crm_slice(crm_b)
        if evidence_b:
            payload["evidence_b"] = _evidence_slice(evidence_b)
        if joint:
            payload["joint"] = _joint_slice(joint)
    return payload


# =========================
# SectionSpec
# =========================

@dataclass
class SectionSpec:
    name: str
    template_placeholder: str
    prompt_path: Path
    fact_slice_fn: Callable[
        [ClientCRM, ClientEvidence, ClientCRM | None, ClientEvidence | None, JointSynthesis | None, bool],
        dict[str, Any],
    ]


SECTION_SPECS: list[SectionSpec] = [
    SectionSpec(
        name="active_plans",
        template_placeholder="active_plans_and_assets",
        prompt_path=PROMPTS_DIR / "section_3_active_plans.md",
        fact_slice_fn=_fact_slice_crm_only,
    ),
    SectionSpec(
        name="family_lifestyle",
        template_placeholder="family_lifestyle_rapport",
        prompt_path=PROMPTS_DIR / "section_4_family_lifestyle.md",
        fact_slice_fn=_fact_slice_narrative,
    ),
    SectionSpec(
        name="executive_summary",
        template_placeholder="executive_summary",
        prompt_path=PROMPTS_DIR / "section_5_executive_summary.md",
        fact_slice_fn=_fact_slice_narrative,
    ),
    SectionSpec(
        name="critical_sensitivities",
        template_placeholder="critical_sensitivities",
        prompt_path=PROMPTS_DIR / "section_6_critical_sensitivities.md",
        fact_slice_fn=_fact_slice_narrative,
    ),
    SectionSpec(
        name="actionable_advice",
        template_placeholder="actionable_advice",
        prompt_path=PROMPTS_DIR / "section_7_actionable_advice.md",
        fact_slice_fn=_fact_slice_narrative,
    ),
    SectionSpec(
        name="first_meeting_agenda",
        template_placeholder="first_meeting_agenda",
        prompt_path=PROMPTS_DIR / "section_8_first_meeting_agenda.md",
        fact_slice_fn=_fact_slice_narrative,
    ),
]


# =========================
# LLM call
# =========================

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


def write_section(
    spec: SectionSpec,
    facts: dict[str, Any],
    llm_client: Any,
) -> str:
    """
    Call the LLM with the section prompt and fact slice.
    Returns an HTML fragment (inner content of the section wrapper).
    """
    import json as _json

    system_prompt = spec.prompt_path.read_text(encoding="utf-8")
    user_content = _json.dumps(facts, ensure_ascii=False, indent=2)

    start = time.perf_counter()

    response = llm_client.responses.create(
        model=_get_model(),
        instructions=system_prompt,
        input=user_content,
    )

    duration_ms = int((time.perf_counter() - start) * 1000)
    raw = str(getattr(response, "output_text", "") or "").strip()

    # Strip accidental markdown fences
    if raw.startswith("```"):
        lines = raw.splitlines()
        raw = "\n".join(lines[1:])
    if raw.endswith("```"):
        raw = raw[: raw.rfind("```")].strip()

    logger.info(
        "Stage D section written",
        extra={
            "section": spec.name,
            "durationMs": duration_ms,
            "chars": len(raw),
        },
    )

    return raw


# =========================
# Public API
# =========================

def write_all_sections(
    crm_a: ClientCRM,
    evidence_a: ClientEvidence,
    crm_b: ClientCRM | None,
    evidence_b: ClientEvidence | None,
    joint: JointSynthesis | None,
    is_joint: bool,
    llm_client: Any | None = None,
) -> dict[str, str]:
    """
    Write each section sequentially, one LLM call at a time.
    Returns dict keyed by template placeholder name.
    """
    if llm_client is None:
        llm_client = _get_client()

    results: dict[str, str] = {}
    errors: list[str] = []

    for spec in SECTION_SPECS:
        facts = spec.fact_slice_fn(crm_a, evidence_a, crm_b, evidence_b, joint, is_joint)
        try:
            results[spec.template_placeholder] = write_section(spec, facts, llm_client)
        except Exception as exc:
            errors.append(spec.name)
            logger.error(
                "Stage D section failed",
                extra={
                    "section": spec.name,
                    "error": str(exc),
                    "errorType": type(exc).__name__,
                },
            )
            results[spec.template_placeholder] = (
                '<p class="not-available">Section unavailable — generation error</p>'
            )

    if errors:
        logger.warning(
            "Stage D completed with errors",
            extra={"failedSections": errors},
        )

    return results
