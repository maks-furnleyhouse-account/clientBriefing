from __future__ import annotations

import logging
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

logger = logging.getLogger(__name__)

EXPECTED_PLACEHOLDERS = {
    "profile_block",
    "hard_facts",
    "active_plans_and_assets",
    "family_lifestyle_rapport",
    "executive_summary",
    "critical_sensitivities",
    "actionable_advice",
    "first_meeting_agenda",
    "generated_date",
}

EXTREME_CARE_MARKER = "EXTREME CARE"


def assemble(template_path: Path, fragments: dict[str, str]) -> str:
    """
    Render the Jinja2 template with the provided fragment dict.
    autoescape is disabled because fragments are trusted HTML.
    """
    env = Environment(
        loader=FileSystemLoader(str(template_path.parent)),
        autoescape=False,
        keep_trailing_newline=True,
    )
    template = env.get_template(template_path.name)
    return template.render(**fragments)


def validate_html(html: str) -> list[str]:
    """
    Validate the assembled HTML. Returns a list of error strings.
    An empty list means the document passed all checks.
    """
    errors: list[str] = []

    if not html.lstrip().startswith("<!DOCTYPE html>"):
        errors.append("Document does not start with <!DOCTYPE html>")

    if EXTREME_CARE_MARKER not in html:
        errors.append("EXTREME CARE warning block is missing from output")

    for placeholder in EXPECTED_PLACEHOLDERS:
        rendered_marker = "{{" + " " + placeholder + " " + "}}"
        alt_marker = "{{" + placeholder + "}}"
        if rendered_marker in html or alt_marker in html:
            errors.append(f"Placeholder '{placeholder}' was not substituted")

    if "{{" in html and "}}" in html:
        errors.append("Unsubstituted Jinja2 placeholders remain in output")

    if html.strip().startswith("```"):
        errors.append("Output starts with a Markdown fence")

    if html.strip().endswith("```"):
        errors.append("Output ends with a Markdown fence")

    if '<script src=' in html:
        errors.append("Output contains external <script src=> reference")

    if '<link rel="stylesheet" href=' in html or "<link rel='stylesheet' href=" in html:
        errors.append("Output contains external <link rel=stylesheet> reference")

    try:
        from lxml import etree
        parser = etree.HTMLParser(recover=True)
        etree.fromstring(html.encode("utf-8"), parser)
        parse_errors = parser.error_log
        for entry in parse_errors:
            if entry.level_name in ("ERROR", "FATAL"):
                errors.append(f"HTML parse error at line {entry.line}: {entry.message}")
    except ImportError:
        try:
            from bs4 import BeautifulSoup
            BeautifulSoup(html, "html.parser")
        except Exception as exc:
            errors.append(f"HTML parse failed: {exc}")

    return errors
