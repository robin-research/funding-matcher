from .schemas import SearchItem
from typing import Iterable
from collections import Counter


class MissingFieldsEvaluator:
    def __init__(self) -> None:
        pass

    def evaluate(self, items: Iterable[SearchItem]) -> dict[str, int]:
        """Count missing field occurrences across items.

        Each item is expected to have a `missing_fields` attribute (list[str]).
        If not present on the item, this will also attempt to read
        `item.eligibility_result.missing_fields` if available.

        Returns a dict ordered from most to least frequent.
        """
        missing_field_counter: Counter[str] = Counter()

        for item in items:
            # Prefer item.missing_fields if present
            missing_fields = getattr(item, "missing_fields", None)

            # Fallback: try eligibility_result.missing_fields
            if (
                missing_fields is None
                and getattr(item, "eligibility_result", None) is not None
            ):
                missing_fields = getattr(item.eligibility_result, "missing_fields", None)

            if not missing_fields:
                continue

            # Normalize a bit: strip whitespace and ignore empty strings
            normalized = [
                f.strip() for f in missing_fields if isinstance(f, str) and f.strip()
            ]
            if normalized:
                missing_field_counter.update(normalized)

        # Convert to an ordered dict (by descending count)
        return dict(missing_field_counter.most_common())
