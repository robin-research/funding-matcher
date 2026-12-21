import os
from pathlib import Path
from typing import Any, Dict, Optional

from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, Field
from src.utils.config_loader import load_config

CONFIG_FILE_PATH = Path(__file__).parent / "config.yaml"

class Configuration(BaseModel):
    extractor_model: Dict[str, Any] = Field(
        default=load_config(CONFIG_FILE_PATH).get("extractor_model", {}),
        title="Extractor Model Configuration",
        description="Configuration for the Extractor model",
        json_schema_extra={
            "langgraph_nodes": ["extract"]
        },
    )

    geolocation: Dict[str, Any] = Field(
        default=load_config(CONFIG_FILE_PATH).get("geolocation", {}),
        title="Geolocation Configuration",
        description="Configuration for geolocation tool parameters",
        json_schema_extra={
            "langgraph_nodes": ["extract"]
        },
    )

    @classmethod
    def from_runnable_config(
        cls, config: Optional[RunnableConfig] = None
    ) -> "Configuration":
        """Create a Configuration instance from a RunnableConfig."""
        configurable = (
            config["configurable"] if config and "configurable" in config else {}
        )

        # Get raw values from environment or config
        raw_values: dict[str, Any] = {
            name: os.environ.get(name.upper(), configurable.get(name))
            for name in cls.model_fields.keys()
        }

        # Filter out None values
        values = {k: v for k, v in raw_values.items() if v is not None}

        return cls(**values)

