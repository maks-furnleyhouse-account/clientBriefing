from __future__ import annotations

import copy
from typing import Any


def strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """
    Prepare a Pydantic-generated JSON schema for OpenAI structured output.

    The Responses API with strict=True requires every object definition to have
    additionalProperties: false and every property listed in required.
    Pydantic v2 emits neither, so we patch them in recursively.
    """
    schema = copy.deepcopy(schema)

    def _walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        if "properties" in node:
            node["additionalProperties"] = False
            all_props = set(node["properties"].keys())
            node["required"] = sorted(all_props | set(node.get("required", [])))
        for value in node.values():
            if isinstance(value, dict):
                _walk(value)
            elif isinstance(value, list):
                for item in value:
                    _walk(item)

    _walk(schema)
    return schema
