import json
import tempfile
from pathlib import Path

import pytest

from pipeline.stage_a_crm import extract_crm, ClientCRM


FIXTURE_CLIENT_INFO = {
    "data": [
        {
            "Full_Name": "Jane Smith",
            "Client_Tier": "Premium",
            "Service_Level": "Ongoing Advisory",
            "Email": "jane.smith@example.com",
            "Phone": "07700 900000",
            "Date_of_Birth": "1965-03-14",
            "Risk_Profile": "Balanced",
            "Employment_Status": "Retired",
            "Total_AUM": "£850,000",
            "Ongoing_Adviser_Fee": "0.75%",
            "Client_Since": "2018-01-01",
        }
    ]
}

FIXTURE_CLIENT_PLAN = {
    "client_id": "123456",
    "plan_ids": ["789"],
    "plans": [
        {
            "plan_id": "789",
            "response": {
                "data": [
                    {
                        "Name": "Jane Smith Investment Portfolio",
                        "Provider": "Quilter",
                        "Product_Type": "GIA",
                        "Total_AUM": "£350,000",
                        "Tax_Position": "Additional Rate",
                        "Income_Requirements": "£30,000 pa",
                    }
                ]
            },
        }
    ],
    "plans_x_clients": {
        "records": [{"id": "pxc1", "Plans": {"id": "789"}, "Client_Owners": {"id": "123456"}}]
    },
}


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


class TestExtractCrmFullPayload:
    def setup_method(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.info_path = self.tmp / "client_info.json"
        self.plan_path = self.tmp / "client_plan.json"
        _write_json(self.info_path, FIXTURE_CLIENT_INFO)
        _write_json(self.plan_path, FIXTURE_CLIENT_PLAN)

    def test_returns_client_crm(self):
        result = extract_crm(self.info_path, self.plan_path)
        assert isinstance(result, ClientCRM)

    def test_profile_name_parsed(self):
        result = extract_crm(self.info_path, self.plan_path)
        assert result.profile.full_name == "Jane Smith"

    def test_profile_tier(self):
        result = extract_crm(self.info_path, self.plan_path)
        assert result.profile.client_tier == "Premium"

    def test_hard_facts_risk_profile(self):
        result = extract_crm(self.info_path, self.plan_path)
        assert result.hard_facts.risk_profile == "Balanced"

    def test_hard_facts_total_aum(self):
        result = extract_crm(self.info_path, self.plan_path)
        assert result.hard_facts.total_aum == "£850,000"

    def test_hard_facts_tax_position_from_plan(self):
        result = extract_crm(self.info_path, self.plan_path)
        assert result.hard_facts.tax_position == "Additional Rate"

    def test_client_plan_present(self):
        result = extract_crm(self.info_path, self.plan_path)
        assert result.client_plan_present is True

    def test_assets_extracted(self):
        result = extract_crm(self.info_path, self.plan_path)
        assert len(result.assets) >= 1
        asset = result.assets[0]
        assert asset.provider == "Quilter"
        assert asset.wrapper_type == "GIA"


class TestExtractCrmMissingFields:
    def setup_method(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.info_path = self.tmp / "client_info.json"
        self.plan_path = self.tmp / "client_plan.json"
        _write_json(self.info_path, {"data": [{"Full_Name": "John Doe"}]})
        _write_json(self.plan_path, {})

    def test_missing_risk_profile_is_none(self):
        result = extract_crm(self.info_path, self.plan_path)
        assert result.hard_facts.risk_profile is None

    def test_missing_dob_is_none(self):
        result = extract_crm(self.info_path, self.plan_path)
        assert result.hard_facts.date_of_birth is None

    def test_no_assets_when_empty_plan(self):
        result = extract_crm(self.info_path, self.plan_path)
        assert result.assets == []


class TestExtractCrmNoPlanFile:
    def setup_method(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.info_path = self.tmp / "client_info.json"
        _write_json(self.info_path, FIXTURE_CLIENT_INFO)

    def test_no_plan_path_is_none_ok(self):
        result = extract_crm(self.info_path, None)
        assert result.client_plan_present is False
        assert result.assets == []

    def test_missing_plan_file_ok(self):
        result = extract_crm(self.info_path, self.tmp / "client_plan.json")
        assert result.client_plan_present is False

    def test_profile_still_parsed_without_plan(self):
        result = extract_crm(self.info_path, None)
        assert result.profile.full_name == "Jane Smith"


class TestExtractCrmLegacyMarkdownJson:
    """Verify that the legacy Markdown-wrapped JSON format still parses."""

    def setup_method(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.info_path = self.tmp / "client_info.json"
        self.info_path.write_text(
            "# Zoho CRM Client\n\n"
            "```json\n"
            + json.dumps(FIXTURE_CLIENT_INFO)
            + "\n```\n",
            encoding="utf-8",
        )

    def test_legacy_format_parsed(self):
        result = extract_crm(self.info_path, None)
        assert result.profile.full_name == "Jane Smith"
