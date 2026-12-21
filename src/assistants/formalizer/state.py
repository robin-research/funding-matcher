from typing import Annotated, List
from pydantic import BaseModel, Field
from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

class OverallState(BaseModel):
    """State for the formalizer graph with message-based conversation history."""
    specification: str = Field(..., description="The specification of the project.")
    messages: Annotated[List[AnyMessage], add_messages] = Field(
        default_factory=list,
        description="Conversation history between system, human, and AI messages"
    )
    code: str = Field(default="", description="The generated code for the project.")
    validation_passed: bool = Field(default=False, description="Whether the code passed validation.")
    validation_errors: List[str] = Field(default_factory=list, description="List of validation errors.")
    validation_warnings: List[str] = Field(default_factory=list, description="List of validation warnings.")
    retry_count: int = Field(default=0, description="Number of retry attempts made.")
    max_retries: int = Field(default=3, description="Maximum number of retry attempts allowed.")

class InputState(BaseModel):
    """Input to the formalizer graph."""
    specification: str = Field(..., description="The specification of the project.")
    max_retries: int = Field(default=3, description="Maximum number of retry attempts allowed.")

class OutputState(BaseModel):
    """Output from the formalizer graph."""
    code: str = Field(default="", description="The generated code for the project.")
    validation_passed: bool = Field(default=False, description="Whether the code passed validation.")
    validation_errors: List[str] = Field(default_factory=list, description="List of validation errors.")
    validation_warnings: List[str] = Field(default_factory=list, description="List of validation warnings.")
    retry_count: int = Field(default=0, description="Number of retry attempts made.")