from __future__ import annotations

import html as _html
from typing import Any

from pipeline.stage_a_crm import ClientCRM


def _e(value: Any) -> str:
    """HTML-escape a value, returning — for None/empty."""
    if value is None:
        return "&#8212;"
    s = str(value).strip()
    return _html.escape(s) if s else "&#8212;"


def _tier_tag_class(tier: str | None) -> str:
    if not tier:
        return "tag-blue"
    t = tier.lower()
    if any(w in t for w in ("platinum", "premium", "gold", "diamond")):
        return "tag-gold"
    if any(w in t for w in ("silver", "standard")):
        return "tag-teal"
    return "tag-blue"


def _tag(label: str, css_class: str) -> str:
    return f'<span class="tag {css_class}">{_html.escape(label)}</span>'


def _status_row(label: str, value: Any) -> str:
    return (
        f'<div class="status-row">'
        f'<span>{_html.escape(label)}</span>'
        f'<span class="status-val">{_e(value)}</span>'
        f'</div>'
    )


def _data_card(label: str, value: Any, sub: str | None = None) -> str:
    sub_html = f'<div class="dc-sub">{_e(sub)}</div>' if sub else ""
    return (
        f'<div class="data-card">'
        f'<div class="dc-label">{_html.escape(label)}</div>'
        f'<div class="dc-value">{_e(value)}</div>'
        f'{sub_html}'
        f'</div>'
    )


def _render_one_profile(crm: ClientCRM, client_label: str | None = None) -> str:
    p = crm.profile
    hf = crm.hard_facts

    label_html = (
        f'<div style="font-size:10px;letter-spacing:1px;text-transform:uppercase;'
        f'color:var(--gold);margin-bottom:8px;">{_html.escape(client_label)}</div>'
        if client_label else ""
    )

    # Tags
    tags: list[str] = []
    if p.client_tier:
        tags.append(_tag(p.client_tier, _tier_tag_class(p.client_tier)))
    if p.service_level:
        tags.append(_tag(p.service_level, "tag-teal"))
    for t in (p.tags or []):
        if t:
            tags.append(_tag(t, "tag-blue"))
    tags_html = (
        f'<div class="tags-block">{"".join(tags)}</div>' if tags else ""
    )

    dob_parts = [v for v in (p.date_of_birth, hf.age) if v]
    dob_html = (
        f'<div class="dob">{_e(" · ".join(dob_parts))}</div>'
        if dob_parts else ""
    )

    address_html = (
        f'<div class="address">{_e(p.address)}</div>'
        if p.address else ""
    )

    # Status panel rows — only include non-None fields
    status_rows = ""
    for label, val in (
        ("Service Level", hf.service_level or p.service_level),
        ("Risk Profile", hf.risk_profile),
        ("Total AUM", hf.total_aum),
        ("Adviser Fee", hf.ongoing_adviser_fee),
        ("Client Since", hf.client_relationship_duration),
        ("Tax Position", hf.tax_position),
    ):
        if val:
            status_rows += _status_row(label, val)

    return (
        f'<div class="profile-main">'
        f'{label_html}'
        f'<div class="names">{_e(p.full_name)}</div>'
        f'{dob_html}'
        f'{address_html}'
        f'{tags_html}'
        f'</div>'
        f'<div class="profile-status">'
        f'<div class="status-label">Client Status</div>'
        f'{status_rows}'
        f'</div>'
    )


def render_profile_block(
    crm_a: ClientCRM,
    crm_b: ClientCRM | None = None,
    is_joint: bool = False,
) -> str:
    if is_joint and crm_b:
        return (
            _render_one_profile(crm_a, client_label=crm_a.profile.full_name or "Client A")
            + _render_one_profile(crm_b, client_label=crm_b.profile.full_name or "Client B")
        )
    return _render_one_profile(crm_a)


def _render_one_hard_facts(crm: ClientCRM, client_label: str | None = None) -> str:
    hf = crm.hard_facts
    p = crm.profile

    label_html = (
        f'<div class="section-title" style="margin-bottom:12px;">'
        f'{_html.escape(client_label)}</div>'
        if client_label else ""
    )

    cards = ""
    for label, value in (
        ("Total AUM", hf.total_aum),
        ("Risk Profile", hf.risk_profile),
        ("Tax Position", hf.tax_position),
        ("Service Level", hf.service_level or p.service_level),
        ("Adviser Fee (Ongoing)", hf.ongoing_adviser_fee),
        ("Client Tier", hf.client_tier or p.client_tier),
        ("Employment", hf.employment_status),
        ("Retirement Status", hf.retirement_status),
        ("Date of Birth", hf.date_of_birth or p.date_of_birth),
        ("Age", hf.age),
        ("Income Requirements", hf.income_requirements),
        ("Client Since", hf.client_relationship_duration),
    ):
        if value:
            cards += _data_card(label, value)

    if not cards:
        cards = '<p class="not-available">No hard facts available from CRM.</p>'

    return f'{label_html}<div class="data-grid">{cards}</div>'


def render_hard_facts(
    crm_a: ClientCRM,
    crm_b: ClientCRM | None = None,
    is_joint: bool = False,
) -> str:
    if is_joint and crm_b:
        name_a = crm_a.profile.full_name or "Client A"
        name_b = crm_b.profile.full_name or "Client B"
        return (
            _render_one_hard_facts(crm_a, client_label=name_a)
            + '<div style="margin-top:20px;"></div>'
            + _render_one_hard_facts(crm_b, client_label=name_b)
        )
    return _render_one_hard_facts(crm_a)
