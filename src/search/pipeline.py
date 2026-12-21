from __future__ import annotations

from typing import List
import asyncio

from .retrieval import Retriever
from .conformance import ConformanceEvaluator
from .rank import (
    EnsembleRanker,
    BucketedRanker,
    AdditiveRanker,
    MultiplicativeRanker,
)
from .schemas import SearchItem, SearchRequest, SearchResponse


class SearchPipeline:
    def __init__(
        self,
        retriever: Retriever | None = None,
        conformance: ConformanceEvaluator | None = None,
    ) -> None:
        self.retriever = retriever or Retriever()
        self.conformance = conformance or ConformanceEvaluator()

    def _get_ranker(self, name) -> EnsembleRanker:
        # Accept either string or Enum-like objects with a 'value'.
        key = getattr(name, "value", name)
        return {
            "bucketed": BucketedRanker(),
            "additive": AdditiveRanker(),
            "multiplicative": MultiplicativeRanker(),
        }.get(key, BucketedRanker())

    def _assemble_and_rank(self, req: SearchRequest, cands: List[SearchItem]) -> SearchResponse:
        # 2) Conformance check top-K
        ids = [str(c.id) for c in cands[: req.conformance_top_k]]
        elig_by_id = self.conformance.evaluate(req.project, ids)
        # 3) Assemble SearchItems
        items: List[SearchItem] = []
        for c in cands:
            el = elig_by_id.get(str(c.id))
            items.append(SearchItem(
                id=c.id,
                text=c.text,
                distance=c.distance,
                eligibility_result=el,
            ))
        # 4) Rank
        ranker = self._get_ranker(req.ranking_strategy)
        ranked_items = ranker.rank(items)
        return SearchResponse(items=ranked_items, debug={})

    def run(self, req: SearchRequest) -> SearchResponse:
        # Sync wrapper that runs the async pipeline
        return asyncio.run(self.arun(req))

    async def arun(self, req: SearchRequest) -> SearchResponse:
        # 1) Retrieve (async)
        cands: List[SearchItem] = await self.retriever.aretrieve(
            req.query, limit=req.retrieve_limit, dataset=req.dataset
        )
        return self._assemble_and_rank(req, cands)
