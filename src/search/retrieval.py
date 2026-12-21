from __future__ import annotations

from typing import List
from uuid import UUID

from src.vectorstore.program_store import ProgramVectorStore
from src.vectorstore.embeddings import Embedder

from .schemas import SearchItem


class Retriever:
    def __init__(self, embedder: Embedder | None = None):
        self.embedder = embedder or Embedder()
        self._stores: dict[str, ProgramVectorStore] = {}

    def _get_store(self, dataset: str) -> ProgramVectorStore:
        if dataset not in self._stores:
            self._stores[dataset] = ProgramVectorStore(
                embedder=self.embedder, collection=f"programs_{dataset}"
            )
        return self._stores[dataset]

    def _results_to_items(self, results) -> List[SearchItem]:
        """Convert Milvus hybrid_search results into our SearchItem list."""
        if not results:
            return []
        hits = results[0]
        items: List[SearchItem] = []
        for hit in hits:
            cid_str = str(hit.get("id")) if isinstance(hit, dict) else str(getattr(hit, "id", ""))
            text = hit.get("text") if isinstance(hit, dict) else getattr(hit, "text", "")
            distance = hit.get("distance") if isinstance(hit, dict) else getattr(hit, "distance", None)
            try:
                dist = float(distance) if distance is not None else None
            except Exception:
                dist = None
            pid = UUID(cid_str)
            items.append(SearchItem(id=pid, text=text or "", distance=dist))
        return items

    def retrieve(self, query: str, limit: int = 10, dataset: str = "default") -> List[SearchItem]:
        """Synchronous retrieval using sync embeddings."""
        store = self._get_store(dataset)
        qv = self.embedder.embed_query(query)
        results = store.hybrid_search(query_text=query, query_dense=qv, limit=limit)
        return self._results_to_items(results)

    async def aretrieve(self, query: str, limit: int = 10, dataset: str = "default") -> List[SearchItem]:
        """Asynchronous retrieval using async embeddings."""
        store = self._get_store(dataset)
        qv = await self.embedder.aembed_query(query)
        results = store.hybrid_search(query_text=query, query_dense=qv, limit=limit)
        return self._results_to_items(results)
