from pydantic import BaseModel, Field

class FormalizerStructuredOutput(BaseModel):
    code: str = Field(
        ...,
        description="Raw Python source code implementing the eligibility check function, as a plain string. Do NOT wrap in JSON or any other format. Do NOT include ```python or ``` delimiters. Start directly with import statements or the function definition.",
    )