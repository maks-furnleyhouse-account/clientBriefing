import json
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from pipeline.stage_a_crm import ClientCRM, ClientProfile, HardFacts
from pipeline.stage_b_evidence import ClientEvidence, EvidenceFact
from pipeline.stage_c_joint import synthesize_joint, JointSynthesis, JointFact


def _make_crm(name: str) -> ClientCRM:
    return ClientCRM(
        profile=ClientProfile(full_name=name),
        hard_facts=HardFacts(risk_profile="Balanced"),
    )


def _make_evidence_with_fact(value: str, source: str, category: str = "family_lifestyle") -> ClientEvidence:
    fact = EvidenceFact(value=value, source_file=source, confidence="high")
    kwargs: dict = {cat: [] for cat in ClientEvidence.model_fields}
    kwargs[category] = [fact]
    return ClientEvidence(**kwargs)


def _make_mock_client(response_json: dict) -> MagicMock:
    mock_response = MagicMock()
    mock_response.output_text = json.dumps(response_json)
    mock_client = MagicMock()
    mock_client.responses.create.return_value = mock_response
    return mock_client


def _empty_synthesis() -> dict:
    return {cat: [] for cat in JointSynthesis.model_fields}


class TestSynthesizeJointSeparableFacts:
    """Two clients with cleanly separable facts."""

    def test_client_a_fact_attributed_correctly(self):
        response = {
            **_empty_synthesis(),
            "family_lifestyle": [
                {
                    "value": "Has two children",
                    "source_file": "notes_a.md",
                    "attribution": "client_a",
                    "confidence": "high",
                    "conflict_note": None,
                }
            ],
        }
        mock_client = _make_mock_client(response)
        crm_a = _make_crm("Alice")
        crm_b = _make_crm("Bob")
        evidence_a = _make_evidence_with_fact("Has two children", "notes_a.md")
        evidence_b = ClientEvidence()

        result = synthesize_joint(crm_a, evidence_a, crm_b, evidence_b, llm_client=mock_client)
        assert isinstance(result, JointSynthesis)
        assert result.family_lifestyle[0].attribution == "client_a"

    def test_source_file_preserved(self):
        response = {
            **_empty_synthesis(),
            "family_lifestyle": [
                {
                    "value": "Has two children",
                    "source_file": "notes_a.md",
                    "attribution": "client_a",
                    "confidence": "high",
                    "conflict_note": None,
                }
            ],
        }
        mock_client = _make_mock_client(response)
        result = synthesize_joint(
            _make_crm("Alice"), _make_evidence_with_fact("Has two children", "notes_a.md"),
            _make_crm("Bob"), ClientEvidence(),
            llm_client=mock_client,
        )
        assert result.family_lifestyle[0].source_file == "notes_a.md"


class TestSynthesizeJointSharedFact:
    """Two clients with one explicit joint fact."""

    def test_joint_attribution(self):
        response = {
            **_empty_synthesis(),
            "narrative_context": [
                {
                    "value": "Both clients are planning to retire in 2028",
                    "source_file": "joint_plan.md",
                    "attribution": "joint",
                    "confidence": "high",
                    "conflict_note": None,
                }
            ],
        }
        mock_client = _make_mock_client(response)
        result = synthesize_joint(
            _make_crm("Alice"), ClientEvidence(),
            _make_crm("Bob"), ClientEvidence(),
            llm_client=mock_client,
        )
        assert result.narrative_context[0].attribution == "joint"


class TestSynthesizeJointConflictingFacts:
    """Two clients with conflicting valuations."""

    def test_conflict_attribution_and_note(self):
        response = {
            **_empty_synthesis(),
            "sensitivities": [
                {
                    "value": "Conflicting property valuations: £500k vs £600k",
                    "source_file": "valuation_a.md",
                    "attribution": "conflict",
                    "confidence": "high",
                    "conflict_note": "Client A documents show £500k; Client B documents show £600k",
                }
            ],
        }
        mock_client = _make_mock_client(response)
        result = synthesize_joint(
            _make_crm("Alice"), ClientEvidence(),
            _make_crm("Bob"), ClientEvidence(),
            llm_client=mock_client,
        )
        fact = result.sensitivities[0]
        assert fact.attribution == "conflict"
        assert fact.conflict_note is not None
        assert len(fact.conflict_note) > 0

    def test_schema_validates_all_attribution_values(self):
        """All five attribution literals must be accepted by the schema."""
        for attribution in ("client_a", "client_b", "joint", "unclear", "conflict"):
            fact = JointFact(
                value="test",
                source_file="test.md",
                attribution=attribution,  # type: ignore[arg-type]
            )
            assert fact.attribution == attribution
