import os
from pathlib import Path
from typing import Any, Dict, Optional

from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, Field

from src.utils.config_loader import load_config

CONFIG_FILE_PATH = Path(__file__).parent / "config.yaml"


class Configuration(BaseModel):
    """Config for the rescraper — mirrors the scraper's shape (model + settings + budget tiers), so
    the editor has the same SGAI capabilities and the same sparsam/standard/gruendlich tiers."""

    rescraper_model: Dict[str, Any] = Field(
        default=load_config(CONFIG_FILE_PATH).get("rescraper_model", {}),
        title="Rescraper Model Configuration",
        description="Chat-model configuration for the rescraper agent (reasoning LLM).",
    )

    rescraper: Dict[str, Any] = Field(
        default=load_config(CONFIG_FILE_PATH).get("rescraper", {}),
        title="Rescraper Settings",
        description="Behavioural settings (e.g. scrape_budget fallback, default tier).",
    )

    rescraper_tiers: Dict[str, Any] = Field(
        default=load_config(CONFIG_FILE_PATH).get("rescraper_tiers", {}),
        title="Rescraper Budget Tiers",
        description="Per-tier credit budget + model + prompt guidance (sparsam/standard/gruendlich).",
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
