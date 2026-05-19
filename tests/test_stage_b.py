import json
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from pipeline.stage_b_evidence import extract_evidence, ClientEvidence, EvidenceFact, _collect_evidence_files


FIXTURE_EVIDENCE_RESPONSE = {
    "family_lifestyle": [
        {"value": "Client has two adult children", "source_file": "meeting_notes.md", "confidence": "high"}
    ],
    "sensitivities": [
        {"value": "Previous complaint about slow paperwork processing", "source_file": "complaint_log.md", "confidence": "high"}
    ],
    "opportunities": [
        {"value": "Unused ISA allowance for current tax year", "source_file": "meeting_notes.md", "confidence": "medium"}
    ],
    "sentiment_quotes": [],
    "communication_preferences": [
        {"value": "Prefers email correspondence over phone calls", "source_file": "meeting_notes.md", "confidence": "high"}
    ],
    "deadlines": [],
    "narrative_context": [
        {"value": "Client approaching retirement in approximately 3 years", "source_file": "meeting_notes.md", "confidence": "medium"}
    ],
}


def _make_mock_client(response_json: dict) -> MagicMock:
    mock_response = MagicMock()
    mock_response.output_text = json.dumps(response_json)

    mock_client = MagicMock()
    mock_client.responses.create.return_value = mock_response
    return mock_client


class TestExtractEvidence:
    def setup_method(self):
        self.tmp = Path(tempfile.mkdtemp())
        # Primary client evidence file
        (self.tmp / "meeting_notes.md").write_text(
            "Client has two adult children. Prefers email.", encoding="utf-8"
        )
        (self.tmp / "complaint_log.md").write_text(
            "Previous complaint about slow paperwork.", encoding="utf-8"
        )
        # CRM files should be excluded
        (self.tmp / "client_info.md").write_text(
            "# Zoho CRM Client\n```json\n{}\n```", encoding="utf-8"
        )
        (self.tmp / "client_plan.md").write_text(
            "# Zoho CRM Client Plan\n```json\n{}\n```", encoding="utf-8"
        )
        # Second client file — should be excluded for primary client
        (self.tmp / "second_client_notes.md").write_text(
            "Second client data.", encoding="utf-8"
        )

    def test_returns_client_evidence(self):
        mock_client = _make_mock_client(FIXTURE_EVIDENCE_RESPONSE)
        result = extract_evidence(self.tmp, "primary_client", llm_client=mock_client)
        assert isinstance(result, ClientEvidence)

    def test_family_lifestyle_parsed(self):
        mock_client = _make_mock_client(FIXTURE_EVIDENCE_RESPONSE)
        result = extract_evidence(self.tmp, "primary_client", llm_client=mock_client)
        assert len(result.family_lifestyle) == 1
        assert result.family_lifestyle[0].value == "Client has two adult children"

    def test_source_file_preserved(self):
        mock_client = _make_mock_client(FIXTURE_EVIDENCE_RESPONSE)
        result = extract_evidence(self.tmp, "primary_client", llm_client=mock_client)
        assert result.family_lifestyle[0].source_file == "meeting_notes.md"

    def test_schema_validation_passes(self):
        mock_client = _make_mock_client(FIXTURE_EVIDENCE_RESPONSE)
        result = extract_evidence(self.tmp, "primary_client", llm_client=mock_client)
        # Pydantic model validates on construction; reaching here means it passed
        assert isinstance(result, ClientEvidence)

    def test_crm_files_excluded(self):
        files = _collect_evidence_files(self.tmp, "primary_client")
        names = {f.name for f in files}
        assert "client_info.md" not in names
        assert "client_plan.md" not in names
        assert "client_info.json" not in names
        assert "client_plan.json" not in names

    def test_second_client_files_excluded_for_primary(self):
        files = _collect_evidence_files(self.tmp, "primary_client")
        names = {f.name for f in files}
        assert "second_client_notes.md" not in names

    def test_second_client_files_included_for_second(self):
        files = _collect_evidence_files(self.tmp, "second_client")
        names = {f.name for f in files}
        assert "second_client_notes.md" in names
        assert "meeting_notes.md" not in names

    def test_empty_dir_returns_empty_evidence(self):
        empty_dir = Path(tempfile.mkdtemp())
        mock_client = _make_mock_client(FIXTURE_EVIDENCE_RESPONSE)
        result = extract_evidence(empty_dir, "primary_client", llm_client=mock_client)
        assert isinstance(result, ClientEvidence)
        # LLM should not have been called
        mock_client.responses.create.assert_not_called()

    def test_sensitivities_parsed(self):
        mock_client = _make_mock_client(FIXTURE_EVIDENCE_RESPONSE)
        result = extract_evidence(self.tmp, "primary_client", llm_client=mock_client)
        assert len(result.sensitivities) == 1
        assert "complaint" in result.sensitivities[0].value.lower()
