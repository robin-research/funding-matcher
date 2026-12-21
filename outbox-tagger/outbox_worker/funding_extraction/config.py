"""Module-level configuration constants for funding_extraction."""

from __future__ import annotations

from pathlib import Path

# Schema version stamped on every output record.
# Bump major on breaking changes to the output structure or semantics.
# Bump minor on additions (new entity types, new theme labels).
SCHEMA_VERSION = "1.0"

# Model pinning. The SHA was looked up via
# `huggingface_hub.HfApi().model_info("fastino/gliner2-base-v1").sha`
# and is pinned here so re-runs months apart produce identical output for
# identical input. Bump this only after re-validating against a labeled
# eval set.
DEFAULT_MODEL_NAME = "fastino/gliner2-base-v1"
DEFAULT_MODEL_REVISION = "f5b2ecedebe4381b088c1cf276f5bf72a52cac54"

# Token budget per extraction call. Programs whose tokenized body exceeds
# this are split into chunks; results are merged with offsets remapped to
# the original body. 1500 leaves room for the ~250-token schema prefix
# within the model's effective context.
DEFAULT_BODY_TOKEN_BUDGET = 1500

# Chunk overlap is in tokens (same unit as the length_function). Keep at 0: with a
# non-zero overlap, the chunk offsets reported by LangChain's text splitter are
# unreliable, which shifts the character spans of extracted entities.
DEFAULT_CHUNK_OVERLAP = 0

# Path to the default taxonomy YAML, shipped alongside the package.
DEFAULT_TAXONOMY_PATH = Path(__file__).parent / "taxonomy.yaml"
