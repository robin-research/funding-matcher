"""Drop the Milvus programs collection so it is rebuilt from scratch on next worker start.

Usage:
    uv run python scripts/reset_vectorstore.py
    MILVUS_URI=http://localhost:19531 uv run python scripts/reset_vectorstore.py
"""
import os
from pymilvus import MilvusClient

uri = os.environ.get("MILVUS_URI", "http://localhost:19531")
token = os.environ.get("MILVUS_TOKEN", "root:Milvus")
collection = os.environ.get("MILVUS_COLLECTION", "programs")

client = MilvusClient(uri=uri, token=token)
if client.has_collection(collection):
    client.drop_collection(collection)
    print(f"Dropped '{collection}' collection from {uri}")
else:
    print(f"'{collection}' collection not found at {uri}, nothing to drop")
