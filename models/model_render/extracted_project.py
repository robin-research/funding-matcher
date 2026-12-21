"""Dynamic schema generation for extracted project with metadata.

Each *leaf* field from the base Project model is wrapped with extraction metadata (value, quote,
reasoning). Nested model fields (e.g. `applicant`, an `Applicant` object) are NOT wrapped as a single
value — instead the wrapper recurses so every leaf INSIDE them (kind, age, legal_form, …) gets its own
value/quote/reasoning. This is a render/transformation of the Project model, not a separate model.
"""

from pydantic import BaseModel, Field, create_model, model_validator
from typing import Optional, Type, Any, Union, get_args, get_origin
import logging

logger = logging.getLogger(__name__)


class FieldMetadataBase(BaseModel):
    """Base class for field metadata with validation.

    Enforces consistency rules:
    - If value exists and wasn't inferred/tool-derived, quote should exist
    - Reasoning always required
    """

    @model_validator(mode='after')
    def validate_quote_consistency(self) -> Any:
        """Validate that quote is present when it should be."""
        value = getattr(self, 'value', None)
        quote = getattr(self, 'quote', None)
        reasoning = getattr(self, 'reasoning', '')

        # Keywords indicating the field was not mentioned (should be null, not false!)
        not_mentioned_keywords = [
            'no information',
            'not mentioned',
            'not found',
            'not stated',
            'not provided',
        ]

        reasoning_lower = reasoning.lower() if reasoning else ''
        indicates_not_mentioned = any(keyword in reasoning_lower for keyword in not_mentioned_keywords)

        # CRITICAL CHECK: If reasoning says "not mentioned", value MUST be None
        if indicates_not_mentioned and value is not None:
            logger.error(
                f"SEMANTIC ERROR: Reasoning says field was not mentioned ('{reasoning}'), "
                f"but value is '{value}'. "
                f"If field is not mentioned, value should be null, not false or any other value. "
                f"This is especially important for boolean fields where false ≠ null."
            )

        # If value exists and reasoning doesn't explain why no quote, warn if quote is missing
        if value is not None and not indicates_not_mentioned and quote is None:
            logger.warning(
                f"Field has value '{value}' but no quote. "
                f"Reasoning: '{reasoning}'. "
                f"Expected a direct quote from text."
            )

        # If value is None, quote should also be None
        if value is None and quote is not None:
            logger.warning(
                f"Field has no value but has quote '{quote}'. "
                f"This is inconsistent. Setting quote to None."
            )
            self.quote = None

        return self


def _nested_basemodel(field_type: Any) -> Optional[Type[BaseModel]]:
    """If `field_type` is a nested Pydantic model (bare or Optional[...]), return that model class.

    Leaf types (str, bool, int, Literal/enum, …) return None. This is what decides whether a field is
    metadata-wrapped (leaf) or recursed into (nested model, so its own leaves are wrapped instead).
    """
    if get_origin(field_type) is Union:
        args = [a for a in get_args(field_type) if a is not type(None)]
        if len(args) == 1:
            field_type = args[0]
        else:
            return None
    if isinstance(field_type, type) and issubclass(field_type, BaseModel):
        return field_type
    return None


def _metadata_model(field_name: str, field_type: Any, field_description: str) -> Type[BaseModel]:
    """Build a `{value, quote, reasoning}` wrapper model for one leaf field.

    `value` is REQUIRED (not defaulted): a weak model otherwise fills only the required `reasoning` and
    omits the value entirely, yielding an all-null Project. The type is still Optional, so "not
    mentioned" is expressed as an explicit value: null — but the key MUST be present in the tool call.
    """
    metadata_class_name = f"{field_name.title().replace('_', '')}Metadata"
    return create_model(
        metadata_class_name,
        __base__=FieldMetadataBase,
        value=(field_type, Field(
            ...,
            description=f"{field_description} IMMER angeben — den extrahierten Wert, oder null, wenn im Text nicht genannt.",
        )),
        quote=(Optional[str], Field(
            default=None,
            description="Direct verbatim quote from source text. None if inferred, tool-derived, or field not found."
        )),
        reasoning=(str, Field(
            ...,
            description="Brief explanation of extraction. Always required. Explain why quote is absent if applicable."
        )),
    )


def _wrap_model(source_model: Type[BaseModel], wrapped_name: str) -> Type[BaseModel]:
    """Recursively build the extraction wrapper for `source_model`.

    Leaf fields → a `{value, quote, reasoning}` metadata model. Nested-model fields → Optional[<the
    recursively-wrapped nested model>], so each of THEIR leaves carries its own metadata rather than the
    whole sub-object sharing a single quote/reasoning.
    """
    wrapped_fields = {}

    for field_name, field_info in source_model.model_fields.items():
        # rebuild_annotation() re-applies annotation-level metadata (constraints/validators) so nothing
        # is silently dropped when the wrapper re-wraps the bare annotation.
        field_type = field_info.rebuild_annotation()
        field_description = field_info.description or f"Field {field_name}"

        # Propagate contextual_description so prompt_schema(..., context) can inject per-context guidance.
        source_extra = field_info.json_schema_extra or {}
        contextual_desc = source_extra.get("contextual_description") if isinstance(source_extra, dict) else None
        json_extra = {"contextual_description": contextual_desc} if contextual_desc else None

        nested = _nested_basemodel(field_type)
        if nested is not None:
            # Nested model: recurse. The field holds the wrapped sub-model (Optional, so it can be null
            # when the whole sub-object — e.g. the applicant — is not determined). Required at this level
            # (`...`) so the key is always present in the tool call: null, or a fully-populated object.
            inner_wrapped = _wrap_model(nested, f"Extracted{nested.__name__}")
            wrapped_fields[field_name] = (
                Optional[inner_wrapped],
                Field(..., description=f"Extracted {field_name.replace('_', ' ')}", json_schema_extra=json_extra),
            )
        else:
            metadata_model = _metadata_model(field_name, field_type, field_description)
            wrapped_fields[field_name] = (
                metadata_model,
                Field(..., description=f"Extracted {field_name.replace('_', ' ')}", json_schema_extra=json_extra),
            )

    return create_model(wrapped_name, __base__=BaseModel, **wrapped_fields)


def _extract_values(wrapper_instance: Any, source_model: Type[BaseModel]) -> dict:
    """Collapse a wrapper instance back to a plain-value dict for `source_model` (recursively).

    Leaf → metadata.value. Nested model → its own value-dict (or None when the sub-object is absent);
    Pydantic then validates that dict into the nested model when the parent is constructed.
    """
    data = {}
    for field_name, field_info in source_model.model_fields.items():
        sub = getattr(wrapper_instance, field_name, None)
        nested = _nested_basemodel(field_info.rebuild_annotation())
        if nested is not None:
            data[field_name] = _extract_values(sub, nested) if sub is not None else None
        else:
            data[field_name] = sub.value if sub is not None else None
    return data


def _extract_metadata(wrapper_instance: Any, source_model: Type[BaseModel]) -> dict:
    """Collapse a wrapper instance to a metadata dict for `source_model` (recursively).

    Leaf → {value, quote, reasoning}. Nested model → a dict of its leaves' metadata (or None when the
    sub-object is absent), so the UI can show a quote/reasoning per applicant sub-field.
    """
    out = {}
    for field_name, field_info in source_model.model_fields.items():
        sub = getattr(wrapper_instance, field_name, None)
        nested = _nested_basemodel(field_info.rebuild_annotation())
        if nested is not None:
            out[field_name] = _extract_metadata(sub, nested) if sub is not None else None
        else:
            out[field_name] = {
                'value': sub.value if sub is not None else None,
                'quote': sub.quote if sub is not None else None,
                'reasoning': sub.reasoning if sub is not None else None,
            }
    return out


def create_extracted_project_schema(project_model: Type[BaseModel]) -> Type[BaseModel]:
    """Dynamically create an extraction schema from a Project model.

    Every leaf field (including those nested inside `applicant`) is wrapped with:
    - value: the original field type (required; Optional so "not mentioned" = explicit null)
    - quote: Optional[str] verbatim quote (None if inferred/tool-derived/missing)
    - reasoning: str extraction explanation (always required)

    Returns a new ExtractedProject model with `to_project()` and `get_metadata()` helpers.
    """
    logger.info(f"Creating extracted project schema from {project_model.__name__}")

    extracted_project = _wrap_model(project_model, "ExtractedProject")

    logger.info(f"Created ExtractedProject with fields: {list(extracted_project.model_fields.keys())}")

    def to_project(self):
        """Convert extracted model back to base Project model (recursing into nested sub-objects)."""
        from models.project import Project
        return Project(**_extract_values(self, project_model))

    def get_metadata(self):
        """Extract metadata for all fields (nested fields yield a nested metadata dict)."""
        return _extract_metadata(self, project_model)

    extracted_project.to_project = to_project
    extracted_project.get_metadata = get_metadata

    try:
        schema = extracted_project.model_json_schema()
        logger.debug(f"Generated JSON schema with {len(schema.get('properties', {}))} properties")
    except Exception as e:
        logger.error(f"Error generating JSON schema: {e}", exc_info=True)

    return extracted_project


# Create the ExtractedProject model at module load time
logger.info("Initializing ExtractedProject from Project model")
from models.project import Project  # noqa: E402 - imported after the factory is defined
ExtractedProject = create_extracted_project_schema(Project)
logger.info("ExtractedProject schema created successfully")


__all__ = ["ExtractedProject", "create_extracted_project_schema"]
