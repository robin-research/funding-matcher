from pydantic import BaseModel, Field
from langgraph.graph import MessagesState
from models.project import Project
from models.model_render.extracted_project import ExtractedProject

class OverallState(BaseModel):
    project_text: str = Field(..., description="The unstructured text description of the project.")
    project: Project = Field(..., description="The structured representation of the project.")

class InputState(BaseModel):
    project_text: str = Field(..., description="The unstructured text description of the project.")

class OutputState(BaseModel):
    project: Project = Field(..., description="The structured representation of the project.")

class AgentState(MessagesState):
    agent_response: ExtractedProject = Field(..., description="The final extracted response with extraction metadata.")