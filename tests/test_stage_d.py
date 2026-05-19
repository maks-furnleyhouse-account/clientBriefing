import json
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from pipeline.stage_a_crm import ClientCRM, ClientProfile, HardFacts, Asset
from pipeline.stage_b_evidence import ClientEvidence, EvidenceFact
from pipeline.stage_d_sections import write_section, write_all_sections, SECTION_SPECS, SectionSpec


def _make_crm(name: str = "Test Client") -> ClientCRM:
    return ClientCRM(
        profile=ClientProfile(full_name=name, client_tier="Premium"),
        hard_facts=HardFacts(risk_profile="Balanced", total_aum="£500,000"),
        assets=[
            Asset(
                provider="Quilter",
                plan_name="ISA",
                wrapper_type="ISA",
                valuation="£50,000",
                ownership="individual",
            )
        ],
    )


def _make_evidence() -> ClientEvidence:
    return ClientEvidence(
        opportunities=[
            EvidenceFact(
                value="Unused ISA allowance remaining",
                source_file="meeting_notes.md",
                confidence="high",
            )
        ],
        family_lifestyle=[
            EvidenceFact(
                value="Has two adult children",
                source_file="meeting_notes.md",
                confidence="high",
            )
        ],
    )


def _make_mock_client(html_fragment: str = "<p>Test section content</p>") -> MagicMock:
    mock_response = MagicMock()
    mock_response.output_text = html_fragment
    mock_client = MagicMock()
    mock_client.responses.create.return_value = mock_response
    return mock_client


def _get_spec(name: str) -> SectionSpec:
    for spec in SECTION_SPECS:
        if spec.name == name:
            return spec
    raise ValueError(f"Unknown section: {name}")


class TestWriteSectionActivePlans:
    """Section 3 — structural section using CRM data only."""

    def test_returns_html_string(self):
        spec = _get_spec("active_plans")
        crm = _make_crm()
        facts = spec.fact_slice_fn(crm, ClientEvidence(), None, None, None, False)
        mock_client = _make_mock_client("<div class='data-grid'><div class='data-card'></div></div>")
        result = write_section(spec, facts, mock_client)
        assert isinstance(result, str)
        assert len(result) > 0

    def test_fact_slice_contains_only_crm(self):
        """Active plans slice must not contain evidence keys."""
        spec = _get_spec("active_plans")
        crm = _make_crm()
        facts = spec.fact_slice_fn(crm, _make_evidence(), None, None, None, False)
        assert "crm_a" in facts
        assert "evidence_a" not in facts

    def test_markdown_fence_stripped(self):
        spec = _get_spec("active_plans")
        crm = _make_crm()
        facts = spec.fact_slice_fn(crm, ClientEvidence(), None, None, None, False)
        mock_client = _make_mock_client("```html\n<div>content</div>\n```")
        result = write_section(spec, facts, mock_client)
        assert not result.startswith("```")
        assert not result.endswith("```")


class TestWriteSectionExecutiveSummary:
    """Section 5 — narrative section using evidence."""

    def test_fact_slice_contains_evidence(self):
        """Executive summary slice must include evidence."""
        spec = _get_spec("executive_summary")
        crm = _make_crm()
        evidence = _make_evidence()
        facts = spec.fact_slice_fn(crm, evidence, None, None, None, False)
        assert "evidence_a" in facts

    def test_joint_slice_includes_both_clients(self):
        """For joint deals, fact slice must include crm_b and evidence_b."""
        spec = _get_spec("executive_summary")
        crm_a = _make_crm("Alice")
        crm_b = _make_crm("Bob")
        evidence_a = _make_evidence()
        evidence_b = _make_evidence()
        facts = spec.fact_slice_fn(crm_a, evidence_a, crm_b, evidence_b, None, True)
        assert "crm_a" in facts
        assert "crm_b" in facts
        assert "evidence_a" in facts
        assert "evidence_b" in facts

    def test_single_client_slice_excludes_crm_b(self):
        """For single client, crm_b must not appear in the slice."""
        spec = _get_spec("executive_summary")
        crm_a = _make_crm("Alice")
        evidence_a = _make_evidence()
        facts = spec.fact_slice_fn(crm_a, evidence_a, None, None, None, False)
        assert "crm_b" not in facts
        assert "evidence_b" not in facts

    def test_returns_html(self):
        spec = _get_spec("executive_summary")
        crm = _make_crm()
        evidence = _make_evidence()
        facts = spec.fact_slice_fn(crm, evidence, None, None, None, False)
        mock_client = _make_mock_client("<div class='narrative'><p>Summary</p></div>")
        result = write_section(spec, facts, mock_client)
        assert "<p>" in result or len(result) > 0


class TestWriteAllSections:
    def test_returns_dict_with_all_placeholders(self):
        mock_client = _make_mock_client("<p>content</p>")
        crm = _make_crm()
        evidence = _make_evidence()
        results = write_all_sections(crm, evidence, None, None, None, False, llm_client=mock_client)
        expected_placeholders = {
            "active_plans_and_assets",
            "family_lifestyle_rapport", "executive_summary", "critical_sensitivities",
            "actionable_advice", "first_meeting_agenda",
        }
        assert expected_placeholders.issubset(results.keys())

    def test_llm_called_for_each_section(self):
        mock_client = _make_mock_client("<p>content</p>")
        crm = _make_crm()
        evidence = _make_evidence()
        write_all_sections(crm, evidence, None, None, None, False, llm_client=mock_client)
        assert mock_client.responses.create.call_count == 6

    def test_section_failure_produces_error_placeholder(self):
        mock_response = MagicMock()
        mock_response.output_text = "<p>ok</p>"
        mock_client = MagicMock()

        call_count = [0]

        def side_effect(*args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                raise RuntimeError("LLM timeout")
            return mock_response

        mock_client.responses.create.side_effect = side_effect
        crm = _make_crm()
        evidence = _make_evidence()
        results = write_all_sections(crm, evidence, None, None, None, False, llm_client=mock_client)
        # All keys should still be present
        assert len(results) == 6
        # At least one should be an error placeholder
        error_fragments = [v for v in results.values() if "generation error" in v]
        assert len(error_fragments) >= 1
