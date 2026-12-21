"""Centralized application configuration using Pydantic Settings.

This module provides type-safe, validated configuration for all components
of the ROBIN Funding Matcher.
"""

from __future__ import annotations

import os
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized application configuration with validation.

    All configuration values can be set via:
    1. Environment variables (highest priority)
    2. .env file
    3. Default values (lowest priority)

    Example:
        settings = Settings()
        print(settings.supabase_url)
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",  # Ignore unknown env vars
    )

    # =========================================================================
    # Supabase Configuration
    # =========================================================================

    supabase_url: str = Field(
        default="http://127.0.0.1:54321",
        description="Supabase instance URL (local or production)",
    )

    supabase_service_role_key: str = Field(
        ...,  # Required field
        description="Supabase service role key for admin operations",
    )

    supabase_wait_timeout: float = Field(
        default=60.0,
        ge=1.0,
        le=300.0,
        description="Timeout in seconds when waiting for Supabase to be ready",
    )

    supabase_fetch_chunk_size: int = Field(
        default=100,
        ge=1,
        le=1000,
        description="Chunk size for fetching programs from Supabase",
    )

    supabase_fetch_max_concurrent: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Maximum concurrent Supabase fetch operations",
    )

    supabase_fetch_retry_attempts: int = Field(
        default=3,
        ge=1,
        le=10,
        description="Number of retry attempts for failed Supabase fetches",
    )

    # =========================================================================
    # Milvus Vector Database Configuration
    # =========================================================================

    milvus_uri: str = Field(
        default="http://localhost:19530",
        description="Milvus connection URI",
    )

    milvus_token: str = Field(
        default="root:Milvus",
        description="Milvus authentication token (user:password format)",
    )

    # =========================================================================
    # Container Runner Pool Configuration
    # =========================================================================

    runner_pool_id: str = Field(
        default="default",
        description="Unique identifier for this process's container pool (used as label value). "
                    "Set to different values in API vs codegen to maintain separate pools.",
    )

    runner_pool_size: int = Field(
        default=2,
        ge=1,
        le=20,
        description="Minimum number of warm containers kept alive at all times (autoscale floor).",
    )

    runner_pool_max_size: int = Field(
        default=10,
        ge=1,
        le=50,
        description="Maximum number of containers the pool may autoscale up to.",
    )

    runner_pool_idle_timeout: float = Field(
        default=300.0,
        gt=0,
        le=3600.0,
        description="Seconds a container may be idle before being removed (down to min size).",
    )

    runner_rotate_every: int = Field(
        default=1,
        ge=0,
        le=100,
        description="Number of executions before rotating a container (0 = never)",
    )

    runner_exec_timeout: float = Field(
        default=30.0,
        gt=0,
        le=300.0,
        description="Timeout in seconds for code execution in runner containers",
    )

    worker_image_name: str = Field(
        default="robin-matcher-code-runner",
        description="Docker image name for code runner containers",
    )

    # =========================================================================
    # API Server Configuration
    # =========================================================================

    api_host: str = Field(
        default="0.0.0.0",
        description="Host address for the API server",
    )

    api_port: int = Field(
        default=8000,
        ge=1,
        le=65535,
        description="Port for the API server",
    )

    api_base_path: str = Field(
        default="",
        description="Base path for API deployment under subpath (e.g., '/api' or empty)",
    )

    @field_validator("api_base_path")
    @classmethod
    def validate_api_base_path(cls, v: str) -> str:
        """Ensure base path starts with / and doesn't end with /."""
        if not v:
            return ""
        if not v.startswith("/"):
            v = "/" + v
        if v.endswith("/") and v != "/":
            v = v.rstrip("/")
        return v

    # =========================================================================
    # Outbox Worker Configuration
    # =========================================================================

    outbox_poll_interval: float = Field(
        default=2.0,
        gt=0,
        le=60.0,
        description="Polling interval in seconds for outbox workers",
    )

    outbox_batch_size: int = Field(
        default=10,
        ge=1,
        le=100,
        description="Number of events to claim per batch",
    )

    outbox_max_concurrent: int = Field(
        default=10,
        ge=1,
        le=50,
        description="Maximum concurrent operations for batch processing",
    )

    outbox_formalization_timeout: float = Field(
        default=60.0,
        gt=0,
        le=600.0,
        description="Timeout in seconds for entire formalization process per program",
    )

    outbox_app_import: str = Field(
        default="src.vectorstore",
        description="Base module path for vectorstore outbox worker imports",
    )

    outbox_embedder: str = Field(
        default="src.vectorstore.embeddings.Embedder",
        description="Full import path for embedder class (vectorstore worker)",
    )

    outbox_store: str = Field(
        default="src.vectorstore.program_store.ProgramVectorStore",
        description="Full import path for vector store class (vectorstore worker)",
    )

    # =========================================================================
    # LangSmith Tracing Configuration
    # =========================================================================

    langsmith_tracing: bool = Field(
        default=False,
        description="Enable LangSmith tracing for LLM operations",
    )

    langsmith_project: str = Field(
        default="robin-funding-matcher",
        description="LangSmith project name for organizing traces",
    )

    langsmith_api_key: str | None = Field(
        default=None,
        description="LangSmith API key (required if tracing is enabled)",
    )

    @field_validator("langsmith_api_key")
    @classmethod
    def validate_langsmith_api_key(cls, v: str | None, info) -> str | None:
        """Ensure API key is provided if tracing is enabled."""
        if info.data.get("langsmith_tracing", False) and not v:
            raise ValueError("langsmith_api_key is required when langsmith_tracing is True")
        return v

    # =========================================================================
    # LLM API Keys
    # =========================================================================

    openai_api_key: str | None = Field(
        default=None,
        description="OpenAI API key for GPT models (extractor, formalizer)",
    )

    cohere_api_key: str | None = Field(
        default=None,
        description="Cohere API key for embeddings",
    )

    opencage_api_key: str | None = Field(
        default=None,
        description="OpenCage API key for geolocation/NUTS code extraction",
    )

    # =========================================================================
    # Logging Configuration
    # =========================================================================

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO",
        description="Global logging level",
    )

    log_format_json: bool = Field(
        default=False,
        description="Use JSON format for logs (recommended for production)",
    )

    # =========================================================================
    # Runtime Worker Configuration (for code-runner container)
    # =========================================================================

    runtime_mode: Literal["sequential", "parallel_batch", "auto"] = Field(
        default="auto",
        description="Execution mode for runtime worker",
    )

    runtime_auto_parallel_min: int = Field(
        default=2000,
        ge=1,
        description="Minimum programs to switch to parallel mode in auto mode",
    )

    runtime_check_timeout: float = Field(
        default=10.0,
        gt=0,
        le=300.0,
        description="Timeout in seconds for check execution batch",
    )

    runtime_parallel_batch_size: int = Field(
        default=1000,
        ge=1,
        description="Number of programs per batch in parallel mode",
    )

    runtime_parallel_max_workers: int | None = Field(
        default=None,
        ge=1,
        description="Maximum worker processes in parallel mode (None = CPU count)",
    )

    # =========================================================================
    # Environment Detection
    # =========================================================================

    @property
    def is_development(self) -> bool:
        """Check if running in development environment."""
        return "localhost" in self.supabase_url or "127.0.0.1" in self.supabase_url

    @property
    def is_docker(self) -> bool:
        """Check if running inside Docker container."""
        return os.path.exists("/.dockerenv") or os.environ.get("RUNNING_IN_DOCKER") == "1"

    # =========================================================================
    # Helper Methods
    # =========================================================================

    def get_supabase_url_for_container(self) -> str:
        """Get Supabase URL adjusted for container environment.

        When running inside Docker, rewrites localhost URLs to use Docker networking.
        Prefers Kong endpoint for local Supabase.
        """
        if not self.is_docker:
            return self.supabase_url

        url = self.supabase_url

        # Check if we can reach Kong endpoint (local Supabase)
        if "localhost" in url or "127.0.0.1" in url:
            # Try Kong first
            kong_url = "http://kong:8000"
            try:
                import httpx
                with httpx.Client(timeout=1.0) as client:
                    client.get(kong_url)
                    return kong_url
            except Exception:
                pass

            # Fallback to host.docker.internal
            return url.replace("localhost", "host.docker.internal").replace(
                "127.0.0.1", "host.docker.internal"
            )

        return url

    def model_dump_safe(self) -> dict:
        """Dump settings with secrets masked."""
        data = self.model_dump()
        # Mask sensitive fields
        sensitive_fields = [
            "supabase_service_role_key",
            "langsmith_api_key",
            "openai_api_key",
            "cohere_api_key",
            "opencage_api_key",
            "milvus_token",
        ]
        for field in sensitive_fields:
            if field in data and data[field]:
                data[field] = "***masked***"
        return data


# Global settings instance
_settings: Settings | None = None


def get_settings() -> Settings:
    """Get or create the global settings instance.

    This function ensures settings are loaded only once and reused.
    Useful for dependency injection in FastAPI.

    Returns:
        Settings instance
    """
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reload_settings() -> Settings:
    """Reload settings from environment (useful for testing).

    Returns:
        New Settings instance
    """
    global _settings
    _settings = Settings()
    return _settings


__all__ = ["Settings", "get_settings", "reload_settings"]
