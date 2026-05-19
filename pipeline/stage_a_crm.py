from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


# =========================
# Pydantic models
# =========================

class Asset(BaseModel):
    provider: str | None = None
    plan_name: str | None = None
    reference: str | None = None
    ownership: str | None = None
    wrapper_type: str | None = None
    valuation: str | None = None
    contributions: str | None = None
    notes: str | None = None


class HardFacts(BaseModel):
    total_aum: str | None = None
    service_level: str | None = None
    ongoing_adviser_fee: str | None = None
    client_relationship_duration: str | None = None
    date_of_birth: str | None = None
    age: str | None = None
    retirement_status: str | None = None
    employment_status: str | None = None
    tax_position: str | None = None
    risk_profile: str | None = None
    income_requirements: str | None = None
    client_tier: str | None = None


class ClientProfile(BaseModel):
    full_name: str | None = None
    client_tier: str | None = None
    service_level: str | None = None
    tags: list[str] = Field(default_factory=list)
    status_summary: str | None = None
    address: str | None = None
    email: str | None = None
    phone: str | None = None
    date_of_birth: str | None = None


class ClientCRM(BaseModel):
    profile: ClientProfile = Field(default_factory=ClientProfile)
    hard_facts: HardFacts = Field(default_factory=HardFacts)
    assets: list[Asset] = Field(default_factory=list)
    raw_client_info: dict[str, Any] = Field(default_factory=dict)
    raw_client_plan: dict[str, Any] = Field(default_factory=dict)
    client_plan_present: bool = False


# =========================
# Extraction helpers
# =========================

def _parse_json_from_file(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Legacy: unwrap JSON fenced block (```json ... ```)
    import re
    match = re.search(r"```json\s*([\s\S]+?)\s*```", text, re.IGNORECASE)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            pass

    logger.warning(
        "Could not parse JSON from file",
        extra={"path": str(path)},
    )
    return {}


def _str_or_none(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s if s else None


def _extract_profile(client_data: dict[str, Any]) -> ClientProfile:
    data = client_data.get("data")
    if isinstance(data, list) and data:
        record = data[0] if isinstance(data[0], dict) else {}
    elif isinstance(data, dict):
        record = data
    else:
        record = client_data

    return ClientProfile(
        full_name=_str_or_none(
            record.get("Full_Name")
            or record.get("full_name")
            or (
                " ".join(filter(None, [
                    record.get("First_Name", ""),
                    record.get("Last_Name", ""),
                ])) or None
            )
        ),
        client_tier=_str_or_none(
            record.get("Client_Tier") or record.get("client_tier")
        ),
        service_level=_str_or_none(
            record.get("Service_Level") or record.get("service_level")
        ),
        tags=[
            str(t) for t in (record.get("Tags") or record.get("tags") or [])
            if t
        ],
        status_summary=_str_or_none(
            record.get("Description") or record.get("description")
        ),
        address=_str_or_none(
            record.get("Mailing_Street")
            or record.get("address")
            or record.get("Mailing_Address")
        ),
        email=_str_or_none(record.get("Email") or record.get("email")),
        phone=_str_or_none(
            record.get("Phone") or record.get("phone") or record.get("Mobile")
        ),
        date_of_birth=_str_or_none(
            record.get("Date_of_Birth") or record.get("date_of_birth") or record.get("DOB")
        ),
    )


def _extract_hard_facts(
    client_data: dict[str, Any],
    plan_data: dict[str, Any],
) -> HardFacts:
    data = client_data.get("data")
    if isinstance(data, list) and data:
        record = data[0] if isinstance(data[0], dict) else {}
    elif isinstance(data, dict):
        record = data
    else:
        record = client_data

    # Merge plan-level facts where available
    plan_records: list[dict[str, Any]] = []
    if plan_data:
        plans = plan_data.get("plans") or []
        for p in plans:
            resp = p.get("response") if isinstance(p, dict) else None
            if isinstance(resp, dict):
                plan_resp_data = resp.get("data")
                if isinstance(plan_resp_data, list) and plan_resp_data:
                    plan_records.append(plan_resp_data[0])
                elif isinstance(plan_resp_data, dict):
                    plan_records.append(plan_resp_data)

    first_plan = plan_records[0] if plan_records else {}

    return HardFacts(
        total_aum=_str_or_none(
            record.get("Total_AUM")
            or record.get("total_aum")
            or first_plan.get("Total_AUM")
        ),
        service_level=_str_or_none(
            record.get("Service_Level") or record.get("service_level")
        ),
        ongoing_adviser_fee=_str_or_none(
            record.get("Ongoing_Adviser_Fee")
            or record.get("ongoing_adviser_fee")
            or first_plan.get("Ongoing_Adviser_Fee")
        ),
        client_relationship_duration=_str_or_none(
            record.get("Client_Since")
            or record.get("client_since")
            or record.get("Relationship_Start_Date")
        ),
        date_of_birth=_str_or_none(
            record.get("Date_of_Birth") or record.get("date_of_birth") or record.get("DOB")
        ),
        age=_str_or_none(record.get("Age") or record.get("age")),
        retirement_status=_str_or_none(
            record.get("Retirement_Status") or record.get("retirement_status")
        ),
        employment_status=_str_or_none(
            record.get("Employment_Status") or record.get("employment_status")
        ),
        tax_position=_str_or_none(
            record.get("Tax_Position")
            or record.get("tax_position")
            or first_plan.get("Tax_Position")
        ),
        risk_profile=_str_or_none(
            record.get("Risk_Profile")
            or record.get("risk_profile")
            or first_plan.get("Risk_Profile")
        ),
        income_requirements=_str_or_none(
            record.get("Income_Requirements")
            or record.get("income_requirements")
            or first_plan.get("Income_Requirements")
        ),
        client_tier=_str_or_none(
            record.get("Client_Tier") or record.get("client_tier")
        ),
    )


def _extract_assets(plan_data: dict[str, Any]) -> list[Asset]:
    assets: list[Asset] = []

    if not plan_data:
        return assets

    plans = plan_data.get("plans") or []

    for plan_entry in plans:
        if not isinstance(plan_entry, dict):
            continue

        resp = plan_entry.get("response")
        if not isinstance(resp, dict):
            continue

        data = resp.get("data")
        records: list[dict[str, Any]] = []

        if isinstance(data, list):
            records = [r for r in data if isinstance(r, dict)]
        elif isinstance(data, dict):
            records = [data]

        for record in records:
            policies = record.get("Policies") or record.get("policies") or []
            if isinstance(policies, list) and policies:
                for policy in policies:
                    if not isinstance(policy, dict):
                        continue
                    assets.append(Asset(
                        provider=_str_or_none(
                            policy.get("Provider") or policy.get("provider")
                        ),
                        plan_name=_str_or_none(
                            policy.get("Plan_Name") or policy.get("plan_name") or policy.get("Name")
                        ),
                        reference=_str_or_none(
                            policy.get("Reference") or policy.get("reference") or policy.get("Policy_Number")
                        ),
                        ownership=_str_or_none(
                            policy.get("Ownership") or policy.get("ownership")
                        ),
                        wrapper_type=_str_or_none(
                            policy.get("Wrapper_Type") or policy.get("wrapper_type") or policy.get("Product_Type")
                        ),
                        valuation=_str_or_none(
                            policy.get("Valuation") or policy.get("valuation") or policy.get("Current_Value")
                        ),
                        contributions=_str_or_none(
                            policy.get("Contributions") or policy.get("contributions")
                        ),
                        notes=_str_or_none(
                            policy.get("Notes") or policy.get("notes")
                        ),
                    ))
            else:
                # Treat the plan record itself as an asset
                assets.append(Asset(
                    provider=_str_or_none(
                        record.get("Provider") or record.get("provider")
                    ),
                    plan_name=_str_or_none(
                        record.get("Name") or record.get("Plan_Name") or record.get("plan_name")
                    ),
                    reference=_str_or_none(
                        record.get("id") or record.get("ID")
                    ),
                    ownership=_str_or_none(
                        record.get("Ownership") or record.get("ownership")
                    ),
                    wrapper_type=_str_or_none(
                        record.get("Product_Type") or record.get("Wrapper_Type") or record.get("Type")
                    ),
                    valuation=_str_or_none(
                        record.get("Total_AUM")
                        or record.get("Valuation")
                        or record.get("Current_Value")
                    ),
                    notes=_str_or_none(
                        record.get("Description") or record.get("Notes")
                    ),
                ))

    return assets


# =========================
# Public API
# =========================

def extract_crm(
    client_info_path: Path,
    client_plan_path: Path | None,
) -> ClientCRM:
    """
    Parse CRM data from JSON files written by prepareDocuments.
    Returns None for missing fields rather than placeholder strings.
    """
    client_data: dict[str, Any] = {}
    plan_data: dict[str, Any] = {}
    client_plan_present = False

    if client_info_path.exists():
        client_data = _parse_json_from_file(client_info_path)
        logger.info(
            "CRM client info loaded",
            extra={"path": str(client_info_path)},
        )
    else:
        logger.warning(
            "CRM client info file not found",
            extra={"path": str(client_info_path)},
        )

    if client_plan_path is not None and client_plan_path.exists():
        plan_data = _parse_json_from_file(client_plan_path)
        client_plan_present = True
        logger.info(
            "CRM client plan loaded",
            extra={"path": str(client_plan_path)},
        )
    else:
        logger.info(
            "CRM client plan not present; proceeding without plan data",
        )

    profile = _extract_profile(client_data)
    hard_facts = _extract_hard_facts(client_data, plan_data)
    assets = _extract_assets(plan_data)

    return ClientCRM(
        profile=profile,
        hard_facts=hard_facts,
        assets=assets,
        raw_client_info=client_data,
        raw_client_plan=plan_data,
        client_plan_present=client_plan_present,
    )
