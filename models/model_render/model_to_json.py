from __future__ import annotations

from typing import Type
from pydantic import BaseModel
import json


def schema_to_json(model: Type[BaseModel]) -> str:
    """Return the model_json_schema() output as pretty JSON string."""
    return json.dumps(model.model_json_schema(), ensure_ascii=False, indent=2)


def _apply_contextual(node: object, context: str) -> None:
    """Recursively move json_schema_extra['contextual_description'][context] into 'description' and
    drop the block, ANYWHERE in the schema tree — top-level properties AND nested models under $defs
    (so a discriminated-union variant's field guidance also reaches the prompt)."""
    if isinstance(node, dict):
        ctx_block = node.get("contextual_description")
        if isinstance(ctx_block, dict):
            if context in ctx_block:
                node["description"] = ctx_block[context]
            del node["contextual_description"]
        for value in node.values():
            _apply_contextual(value, context)
    elif isinstance(node, list):
        for item in node:
            _apply_contextual(item, context)


def prompt_schema(model: Type[BaseModel], context: str) -> str:
    """Return model_json_schema JSON with contextual_description[context] moved into 'description'.

    Walks the WHOLE schema (top-level properties and nested $defs): for every field carrying a
    json_schema_extra['contextual_description'][context] string, set/overwrite property['description']
    with it, then remove the 'contextual_description' block to reduce noise. Any prior 'description' is
    overwritten when a contextual one exists; fields without the context key remain unchanged.
    """
    raw = model.model_json_schema()
    _apply_contextual(raw, context)
    return json.dumps(raw, ensure_ascii=False, indent=2) + "\n"


def get_field_descriptions(model: Type[BaseModel], context: str) -> dict[str, str]:
    """Extract field_name -> contextual_description[context] mapping from a Pydantic model.

    Args:
        model: The Pydantic model class
        context: The context key (e.g., 'user', 'formalizer', 'extractor')

    Returns:
        Dictionary mapping field names to their contextual descriptions.
        Falls back to the base description if contextual description is not available.
    """
    raw = model.model_json_schema()
    props = raw.get("properties", {})
    result = {}

    for field_name, spec in props.items():
        ctx_block = spec.get("contextual_description") or {}
        if isinstance(ctx_block, dict) and context in ctx_block:
            result[field_name] = ctx_block[context]
        elif "description" in spec:
            result[field_name] = spec["description"]

    return result


__all__ = ["schema_to_json", "prompt_schema", "get_field_descriptions"]
