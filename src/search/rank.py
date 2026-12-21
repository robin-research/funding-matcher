from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Iterable, List

from models.eligibility import EligibilityStatus
from .schemas import SearchItem


class EnsembleRanker(ABC):
    """Abstract base for ranking ensembles.

    Subclasses implement a single `rank` method following SRP (single responsibility),
    taking an iterable of SearchItem and returning a sorted list.
    """

    @abstractmethod
    def rank(self, items: Iterable[SearchItem]) -> List[SearchItem]:
        raise NotImplementedError

    @staticmethod
    def _base_score(it: SearchItem) -> float:
        return (
            it.distance or 0.0
        )  # The higher distance, the better; don't get deceived by Milvus


class BucketedRanker(EnsembleRanker):
    """Ranks by eligibility bucket first, then by base score.

    Only a *confident negative* is demoted: INELIGIBLE means a modeled rule was
    actively violated. ELIGIBLE, NEEDS_REVIEW and unknown (None) share the top
    bucket and are ordered purely by semantic relevance — the eligibility verdict
    comes from auto-generated code over often-incomplete project data, so it is
    not authoritative enough to push a less-relevant "eligible" program above a
    highly-relevant "needs clarification" one.
    """

    def __init__(self) -> None:
        # Lower bucket sorts first
        self._bucket_map = {
            EligibilityStatus.ELIGIBLE: 0,
            EligibilityStatus.NEEDS_REVIEW: 0,
            None: 0,
            EligibilityStatus.INELIGIBLE: 1,
        }

    def rank(self, items: Iterable[SearchItem]) -> List[SearchItem]:
        return sorted(
            items,
            key=lambda x: (
                self._bucket_map.get(
                    (x.eligibility_result.status if x.eligibility_result else None),
                    self._bucket_map[None],
                ),
                -self._base_score(x),
            ),
        )


class AdditiveRanker(EnsembleRanker):
    """Additively blends base score with eligibility bonus."""

    def __init__(
        self,
        *,
        base_weight: float = 1.0,
        eligible_bonus: float = 0.01,
        needs_review_bonus: float = 0.0,
        ineligible_bonus: float = -0.02,
        unknown_bonus: float = 0.0,
    ) -> None:
        # Additive blend: composite = base_weight * base_score + bonus(status)
        self._base_weight = base_weight
        self._bonus_map = {
            EligibilityStatus.ELIGIBLE: eligible_bonus,
            EligibilityStatus.NEEDS_REVIEW: needs_review_bonus,
            EligibilityStatus.INELIGIBLE: ineligible_bonus,
            None: unknown_bonus,
        }

    def rank(self, items: Iterable[SearchItem]) -> List[SearchItem]:
        out: List[SearchItem] = []
        for it in items:
            base = self._base_score(it)
            status = it.eligibility_result.status if it.eligibility_result else None
            bonus = self._bonus_map.get(status, self._bonus_map[None])
            comp = self._base_weight * base + bonus
            it.composite_score = comp
            out.append(it)
        return sorted(out, key=lambda x: (-(x.composite_score or 0.0)))


class MultiplicativeRanker(EnsembleRanker):
    """Multiplicatively blends base score with eligibility factor."""

    def __init__(
        self,
        *,
        eligible_factor: float = 1.5,
        needs_review_factor: float = 1.0,
        ineligible_factor: float = 0.5,
        unknown_factor: float = 1.0,
    ) -> None:
        # Multiplicative blend: composite = base_score * factor(status)
        self._factor_map = {
            EligibilityStatus.ELIGIBLE: eligible_factor,
            EligibilityStatus.NEEDS_REVIEW: needs_review_factor,
            EligibilityStatus.INELIGIBLE: ineligible_factor,
            None: unknown_factor,
        }

    def rank(self, items: Iterable[SearchItem]) -> List[SearchItem]:
        out: List[SearchItem] = []
        for it in items:
            base = self._base_score(it)
            status = it.eligibility_result.status if it.eligibility_result else None
            factor = self._factor_map.get(status, self._factor_map[None])
            comp = base * factor
            it.composite_score = comp
            out.append(it)
        return sorted(out, key=lambda x: (-(x.composite_score or 0.0)))