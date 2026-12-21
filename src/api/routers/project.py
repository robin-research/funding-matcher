from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from langchain_core.runnables import RunnableConfig
from langchain_core.messages import HumanMessage

from src.api.routers.attachments import AttachmentItem, build_context_text
from src.assistants.extractor.graph import graph as extractor_graph
from models.project import Project
from models.model_render.extracted_project import ExtractedProject
from models.model_render.model_to_json import get_field_descriptions
from typing import Any, Dict, List, Optional


router = APIRouter(prefix="/project", tags=["project"])


class ProjectExtractRequest(BaseModel):
	text: str = Field("", description="Unstructured project description text")
	attachments: Optional[List[AttachmentItem]] = Field(
		None,
		description=(
			"Documents the user uploaded on step 1. Combined server-side with "
			"`text` into a single context block; each attachment is wrapped as "
			"`<ANHANG datei=\"…\">…</ANHANG>` so the extractor sees the full input."
		),
	)

class FieldMetadata(BaseModel):
	"""Metadata for a single extracted LEAF field."""
	value: Optional[object] = Field(None, description="The extracted value")
	quote: Optional[str] = Field(None, description="Direct quote from source text")
	reasoning: str = Field(..., description="Explanation of extraction")

class ProjectExtractResponse(BaseModel):
	project: Project = Field(..., description="Extracted project data")
	# Leaf fields map to a FieldMetadata ({value, quote, reasoning}); a nested field (e.g. `applicant`)
	# maps to a dict of its OWN leaves' FieldMetadata, so each sub-field carries its own quote/reasoning.
	# Typed as Any to allow that one-level nesting.
	metadata: Dict[str, Any] = Field(..., description="Extraction metadata per field (nested for sub-objects)")


# Free-text extraction convenience (delegates to extractor graph)
@router.post("/extract", response_model=ProjectExtractResponse, summary="Extract structured Project from free text with metadata")
async def extract_project(req: ProjectExtractRequest):  # type: ignore[valid-type]
	# Server-side combining: text + attachments → single context string the
	# extractor sees. Keeps frontend stateless about how documents are framed.
	text = build_context_text(req.text, req.attachments)
	if not text:
		raise HTTPException(status_code=400, detail="Bitte geben Sie eine Projektbeschreibung ein.")
	try:
		# The extractor graph expects an input dict with key 'messages'
		result = extractor_graph.invoke(
			{"messages": [HumanMessage(content=text)]},
			RunnableConfig(
				recursion_limit=10,
				configurable={},
				tags=["extraction", "project-extraction", "project-api"],
				metadata={"component": "extractor", "source": "project-api"}
			)
		).get("agent_response")  # type: ignore[arg-type]

		# Result should be an ExtractedProject instance
		if not isinstance(result, ExtractedProject):
			raise ValueError(f"Extractor returned unexpected type: {type(result)}")

		# Convert extracted project to plain project
		project = result.to_project()

		# Extract metadata — already shaped as {leaf: {value,quote,reasoning}} with nested sub-objects
		# (e.g. applicant → {kind: {...}, legal_form: {...}, …}) carried through verbatim for the UI.
		metadata = result.get_metadata()

		return ProjectExtractResponse(project=project, metadata=metadata)
	except Exception as e:  # noqa: BLE001
		raise HTTPException(status_code=500, detail=f"Auswertung fehlgeschlagen: {e}") from e
	
# Return raw Project JSON Schema (suitable for dynamic form generation)
@router.get("/schema", summary="Return Project JSON Schema")
async def project_schema():
	return {"schema": Project.model_json_schema()}


# Return field name to user-friendly description mapping
@router.get("/field-descriptions", summary="Return user-friendly field descriptions")
async def field_descriptions():
	"""Return a mapping of field names to their user-friendly descriptions.

	This is useful for displaying missing field messages in a human-readable format.
	"""
	return get_field_descriptions(Project, "user")


__all__ = ["router"]
