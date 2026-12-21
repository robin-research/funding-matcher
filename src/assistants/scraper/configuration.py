import os
from pathlib import Path
from typing import Any, Dict, Optional

from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, Field

from src.utils.config_loader import load_config

CONFIG_FILE_PATH = Path(__file__).parent / "config.yaml"


class Configuration(BaseModel):
    scraper_model: Dict[str, Any] = Field(
        default=load_config(CONFIG_FILE_PATH).get("scraper_model", {}),
        title="Scraper Model Configuration",
        description="Chat-model configuration for the scraper agent (reasoning LLM).",
        json_schema_extra={"langgraph_nodes": ["scrape"]},
    )

    scraper: Dict[str, Any] = Field(
        default=load_config(CONFIG_FILE_PATH).get("scraper", {}),
        title="Scraper Settings",
        description="Behavioural settings (e.g. scrape_budget).",
        json_schema_extra={"langgraph_nodes": ["scrape"]},
    )

    scraper_tiers: Dict[str, Any] = Field(
        default=load_config(CONFIG_FILE_PATH).get("scraper_tiers", {}),
        title="Scraper Budget Tiers",
        description="Per-tier credit budget + model + prompt guidance (sparsam/standard/gruendlich).",
        json_schema_extra={"langgraph_nodes": ["scrape"]},
    )

    @classmethod
    def from_runnable_config(
        cls, config: Optional[RunnableConfig] = None
    ) -> "Configuration":
        """Create a Configuration instance from a RunnableConfig."""
        configurable = (
            config["configurable"] if config and "configurable" in config else {}
        )

        raw_values: dict[str, Any] = {
            name: os.environ.get(name.upper(), configurable.get(name))
            for name in cls.model_fields.keys()
        }
        values = {k: v for k, v in raw_values.items() if v is not None}
        return cls(**values)
