import os
from pathlib import Path
from typing import Any, Dict, Optional

from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, Field
from src.utils.config_loader import load_config

CONFIG_FILE_PATH = Path(__file__).parent / "config.yaml"

class Configuration(BaseModel):
    formalizer_model: Dict[str, Any] = Field(
        default=load_config(CONFIG_FILE_PATH).get("formalizer_model", {}),
        title="Formalizer Model Configuration",
        description="Configuration for the Formalizer model",
        json_schema_extra={
            "langgraph_nodes": ["initialize_messages", "call_model", "validate", "repair"]
        },
    )

    geolocation: Dict[str, Any] = Field(
        default=load_config(CONFIG_FILE_PATH).get("geolocation", {}),
        title="Geolocation Configuration",
        description="Configuration for the NUTS geolocation lookup tool",
        json_schema_extra={
            "langgraph_nodes": ["call_model"]
        },
    )

    max_retries: int = Field(
        default=load_config(CONFIG_FILE_PATH).get("max_retries", 3),
        title="Maximum Retry Attempts",
        description="Fallback repair-attempt cap when no tier is set (tiers override this).",
    )

    formalizer_tiers: Dict[str, Any] = Field(
        default=load_config(CONFIG_FILE_PATH).get("formalizer_tiers", {}),
        title="Formalizer Budget Tiers",
        description="Per-tier model_overrides + max_retries (sparsam/standard/gruendlich).",
    )

    tier: str = Field(
        default="sparsam",
        title="Pipeline Tier",
        description="Which tier's settings to apply (carried on the codegen outbox payload).",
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
