import os
from pathlib import Path
from typing import Any, Dict, Optional

from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, Field

from src.utils.config_loader import load_config

CONFIG_FILE_PATH = Path(__file__).parent / "config.yaml"


class Configuration(BaseModel):
    advisor_model: Dict[str, Any] = Field(
        default=load_config(CONFIG_FILE_PATH).get("advisor_model", {}),
        title="Advisor Model Configuration",
        description="Configuration for the Advisor chat model",
        json_schema_extra={"langgraph_nodes": ["call_model"]},
    )

    max_iterations: int = Field(
        default=load_config(CONFIG_FILE_PATH).get("max_iterations", 6),
        title="Maximum Tool-Loop Iterations",
        description="Upper bound on call_model → tools loops within a single turn",
    )

    @classmethod
    def from_runnable_config(
        cls, config: Optional[RunnableConfig] = None
    ) -> "Configuration":
        configurable = (
            config["configurable"] if config and "configurable" in config else {}
        )

        raw_values: dict[str, Any] = {
            name: os.environ.get(name.upper(), configurable.get(name))
            for name in cls.model_fields.keys()
        }

        values = {k: v for k, v in raw_values.items() if v is not None}

        return cls(**values)
