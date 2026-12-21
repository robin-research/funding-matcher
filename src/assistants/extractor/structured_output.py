from pydantic import BaseModel, Field
from models.project import Project

class ExtractorStructuredOutput(BaseModel):
    project: Project = Field(..., description="The extracted Project object.")