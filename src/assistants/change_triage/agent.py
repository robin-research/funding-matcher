"""Change-triage agent — judge a Veraltet source's diff, per hunk (see
docs/change-triage-agent.md).

Structured output, no tools. Hunks are split into ≤ ``MAX_HUNKS_PER_CALL`` batches, one LLM call
each, and merged by (global) hunk index; any hunk the model omits is **re-judged** in a fresh,
smaller reminded call (bounded), so every hunk ends up with a verdict + note. Pure helpers
(grouping / rendering / merging) are separated from the network call so they can be unit-tested
without a model."""

from __future__ import annotations

import json
import logging
import math
import os
from typing import Any, Dict, List, Optional

from langchain.chat_models.base import init_chat_model
from langchain_core.messages import HumanMessage, SystemMessage

from src.assistants.change_triage.configuration import Configuration
from src.assistants.change_triage.prompts import INSTRUCTION_PROMPT, SYSTEM_PROMPT
from src.assistants.change_triage.schema import HunkVerdict, TriageResult

logger = logging.getLogger(__name__)

MAX_HUNKS_PER_CALL = 5
_DESCRIPTION_CAP = 6000  # keep the prompt bounded; the head carries the funding facts
_JUDGE_RETRIES = 2       # re-ask for hunks the model omitted before falling back
# note stamped on a hunk the model still didn't judge after retries — surfaced (not dropped) so a
# triaged source never has a silently blank hunk.
_UNJUDGED_NOTE = "Nicht automatisch beurteilt."


def _chunk(items: List[int], size: int) -> List[List[int]]:
    return [items[i:i + size] for i in range(0, len(items), size)]


def group_indices(n: int, max_size: int = MAX_HUNKS_PER_CALL) -> List[List[int]]:
    """Split ``range(n)`` into ceil(n/max_size) roughly-equal contiguous groups, each ≤ max_size
    (7 → [4,3], 12 → [4,4,4], ≤5 → one group). Avoids a lonely 1-hunk tail so every call keeps
    useful cross-hunk context."""
    if n <= 0:
        return []
    if n <= max_size:
        return [list(range(n))]
    groups = math.ceil(n / max_size)
    base, extra = divmod(n, groups)
    out: List[List[int]] = []
    start = 0
    for g in range(groups):
        size = base + (1 if g < extra else 0)
        out.append(list(range(start, start + size)))
        start += size
    return out


def _fmt_at(at: Any) -> str:
    """Compact timestamp for the trail — the date part of an ISO string, else raw."""
    s = str(at or "")
    return s[:10] if len(s) >= 10 and s[4:5] == "-" else s


def _render_hunks(
    hunks: List[List[str]], indices: List[int], trails: Optional[Dict[int, List[Dict[str, Any]]]] = None
) -> str:
    """Render one batch as ``<ÄNDERUNG nr="…">`` blocks; the nr is the GLOBAL hunk index the model
    must echo back in its verdict. Each hunk with a recorded trail gets a nested ``<VERLAUF>`` block
    (newest first) — the recurring-vs-one-time signal."""
    trails = trails or {}
    blocks = []
    for i in indices:
        body = "\n".join(hunks[i])
        block = f'<ÄNDERUNG nr="{i}">\n{body}'
        trail = trails.get(i) or []
        if trail:
            rows = "\n".join(
                f"  - {_fmt_at(e.get('at'))}: {' / '.join(e.get('lines') or []) or '(leer)'}"
                for e in trail
            )
            block += ('\n<VERLAUF hinweis="frühere Werte an dieser Stelle, neueste zuerst">\n'
                      f'{rows}\n</VERLAUF>')
        block += "\n</ÄNDERUNG>"
        blocks.append(block)
    return "\n\n".join(blocks)


def _extract_result(message: Any) -> Optional[TriageResult]:
    """Reconstruct TriageResult from a tool call, or — for providers that emit plain JSON
    despite tool_choice='any' — from the message content. None if neither parses."""
    tool_calls = getattr(message, "tool_calls", None) or []
    for tc in tool_calls:
        if tc.get("name") == "TriageResult":
            try:
                return TriageResult(**tc["args"])
            except (TypeError, ValueError) as e:
                logger.warning("TriageResult tool args invalid: %s", e)
    content = getattr(message, "content", None)
    if isinstance(content, str) and content.strip():
        try:
            return TriageResult(**json.loads(content))
        except (json.JSONDecodeError, TypeError, ValueError):
            pass
    return None


def _invoke_batch(
    model_config: Dict[str, Any],
    program: Dict[str, Any],
    source: Dict[str, Any],
    hunks: List[List[str]],
    indices: List[int],
    today: str,
    reminder: bool = False,
    trails: Optional[Dict[int, List[Dict[str, Any]]]] = None,
) -> List[HunkVerdict]:
    """One LLM call for one batch of hunks. Returns whatever verdicts the model gave (validated,
    but not yet completed for missing indices — the caller handles that). ``reminder`` adds a
    correction line for a re-judge pass (the model omitted these hunks the first time)."""
    system = SYSTEM_PROMPT
    human = (
        INSTRUCTION_PROMPT.replace("{TODAY}", today)
        .replace("{PROGRAM_NAME}", str(program.get("name") or ""))
        .replace("{ORGANIZATION}", str(program.get("organization") or ""))
        .replace("{SOURCE_URL}", str(source.get("url") or ""))
        .replace("{DESCRIPTION}", (str(program.get("description") or "")[:_DESCRIPTION_CAP]))
        .replace("{HUNKS}", _render_hunks(hunks, indices, trails))
    )
    if reminder:
        human += ("\n\nWICHTIG: Für die oben gezeigten Änderungen fehlt noch ein Urteil. Gib für "
                  "JEDE gezeigte Änderung genau ein Urteil zurück und übernimm die Nummer exakt.")
    model = init_chat_model(**model_config).bind_tools([TriageResult], tool_choice="any")
    # LangSmith: tag + name + metadata so these runs are filterable and each shows exactly which
    # hunks were in the batch and whether it's a re-judge (auto-traced when LANGSMITH_* is set).
    response = model.invoke(
        [SystemMessage(content=system), HumanMessage(content=human)],
        config={
            "run_name": "change-triage/re-judge" if reminder else "change-triage",
            "tags": ["change-triage", "change-triage:re-judge" if reminder else "change-triage:initial"],
            "metadata": {
                "program_id": program.get("id"),
                "source_url": source.get("url"),
                "hunk_indices": indices,
                "n_hunks": len(indices),
                "reminder": reminder,
            },
        },
    )
    result = _extract_result(response)
    if result is None:
        logger.warning("triage batch returned no parseable verdict (indices=%s)", indices)
        return []
    allowed = set(indices)
    return [v for v in result.verdicts if v.index in allowed]


def triage_source(
    program: Dict[str, Any],
    source: Dict[str, Any],
    hunks: List[List[str]],
    today: str,
    trails: Optional[Dict[int, List[Dict[str, Any]]]] = None,
    config: Optional[Dict[str, Any]] = None,
) -> List[HunkVerdict]:
    """Judge every hunk of one source. Batches into ≤ MAX_HUNKS_PER_CALL groups, merges by global
    index; **re-judges** any hunk the model omitted (a fresh, smaller call with a reminder, up to
    ``_JUDGE_RETRIES`` passes) so coverage is complete. Guarantees exactly one verdict per hunk —
    anything still missing after retries gets a safe ``keep`` with a surfaced ``_UNJUDGED_NOTE``,
    so a missing verdict never leads to suppression and never leaves a silently blank hunk."""
    if not hunks:
        return []
    model_config = dict(Configuration.from_runnable_config(config).triage_model)
    api_key = os.environ.get("OPENROUTER_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if api_key:
        model_config["api_key"] = api_key

    by_index: Dict[int, HunkVerdict] = {}

    def _run(indices: List[int], reminder: bool) -> None:
        try:
            for v in _invoke_batch(model_config, program, source, hunks, indices, today,
                                   reminder=reminder, trails=trails):
                by_index.setdefault(v.index, v)
        except Exception as e:  # noqa: BLE001 - one bad batch must not sink the rest
            logger.exception("triage batch failed (indices=%s): %s", indices, e)

    for indices in group_indices(len(hunks)):
        _run(indices, reminder=False)

    # re-ask for hunks the model dropped (returned fewer verdicts than hunks) — a smaller, reminded
    # call complies far better than the first over-full one.
    for _ in range(_JUDGE_RETRIES):
        missing = [i for i in range(len(hunks)) if i not in by_index]
        if not missing:
            break
        logger.info("change-triage: re-judging %d omitted hunk(s): %s", len(missing), missing)
        for batch in _chunk(missing, MAX_HUNKS_PER_CALL):
            _run(batch, reminder=True)

    return [
        by_index.get(i) or HunkVerdict(index=i, decision="keep", note=_UNJUDGED_NOTE)
        for i in range(len(hunks))
    ]
