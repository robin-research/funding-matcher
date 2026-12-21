"""LangGraph rescraper agent.

Same budget-aware ReAct scaffold as the scraper (``call_model`` ⇄ ``run_tools``, ending by calling
a terminal structured-output tool), reusing the scraper's SGAI tools and budget accounting — but
the terminal tool is ``EmitRescrape`` and there is no URL-validation node (it emits no sources, it
edits an existing description). It usually needs zero fetches: the changed source's new text is
already provided; ``scrape_page``/``extract_page`` are only for a change hiding behind a new/changed
reference (link/PDF).
"""

from __future__ import annotations

import datetime
import json
import logging
import os
from typing import Any, List, Optional

from dotenv import load_dotenv
from langchain.chat_models.base import init_chat_model
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from src.assistants.rescraper.configuration import Configuration
from src.assistants.rescraper.prompts import (
    BUDGET_GUIDANCE,
    RESCRAPER_INSTRUCTION_PROMPT,
    RESCRAPER_SYSTEM_PROMPT,
)
from src.assistants.rescraper.schema import EmitRescrape
from src.assistants.rescraper.state import RescraperState
from src.assistants.scraper.graph import (
    _BUDGET_EXCEEDED_MSG,
    _FETCH_COST,
    _TOOLS_BY_NAME,
    _budget_too_low_msg,
    _credits_used,
)
from src.assistants.scraper.tools import SCRAPER_TOOLS
from src.assistants.scraper import url_validation as urlval

load_dotenv(override=True)
logger = logging.getLogger(__name__)

_DEFAULT_TIER = "standard"
_DESCRIPTION_CAP = 8000   # keep the prompt bounded
_SOURCE_TEXT_CAP = 6000   # per changed source
_DIFF_CAP = 6000          # per changed source — a full-site rewrite can be one huge diff; cap it so
                          # it can't blow the context window (the agent re-fetches the live page anyway)


def _tier_settings(state: RescraperState, config: RunnableConfig):
    """Resolve (credit_budget, model_override, guidance_key) for the job's tier (default standard)."""
    configurable = Configuration.from_runnable_config(config)
    tiers = configurable.rescraper_tiers or {}
    default = (configurable.rescraper or {}).get("default_tier", _DEFAULT_TIER)
    tier = (state.get("tier") or default).lower()
    t = tiers.get(tier) or tiers.get(_DEFAULT_TIER) or {}
    budget = int(t.get("credit_budget", (configurable.rescraper or {}).get("scrape_budget", 8)))
    return budget, t.get("model"), t.get("guidance", _DEFAULT_TIER)


def _fmt_changes(sources: List[dict]) -> str:
    """One block per changed source: the diff (visible text) + the triage title/note annotations."""
    blocks = []
    for s in sources:
        url = s.get("url", "")
        diff = "\n".join(s.get("diff") or [])
        if len(diff) > _DIFF_CAP:
            diff = diff[:_DIFF_CAP] + "\n… [Diff gekürzt — sehr große Änderung; hol den aktuellen Stand per scrape_page]"
        block = f'<QUELLE url="{url}">\n{diff}'
        ann = [
            f"  - {(t or '').strip()}: {(n or '').strip()}".rstrip(": ").rstrip()
            for t, n in zip(s.get("keep_titles") or [], s.get("keep_notes") or [])
            if (t or n)
        ]
        if ann:
            block += "\nTriage-Einschätzung (welche Aussage betroffen ist):\n" + "\n".join(ann)
        block += "\n</QUELLE>"
        blocks.append(block)
    return "\n\n".join(blocks) if blocks else "(keine)"


def _fmt_source_text(sources: List[dict]) -> str:
    blocks = []
    for s in sources:
        text = str(s.get("last_content") or "")[:_SOURCE_TEXT_CAP]
        if text.strip():
            blocks.append(f'<QUELLE url="{s.get("url", "")}">\n{text}\n</QUELLE>')
    return "\n\n".join(blocks) if blocks else "(kein Quelltext vorhanden)"


def _fmt_sources(all_sources: List[dict]) -> str:
    """Every active reference + reachability (so the agent can decide add/replace/remove)."""
    lines = []
    for s in all_sources:
        if not s.get("url"):
            continue
        if s.get("reachable") is False:
            since = str(s.get("unreachable_since") or "")[:10]
            status = f"offline{f' seit {since}' if since else ''}"
        else:
            status = "erreichbar"
        lines.append(f"- {s.get('url')} ({s.get('source_type') or 'html'}, {status})")
    return "\n".join(lines) if lines else "(keine)"


def _extract_rescrape(message: Any) -> Optional[EmitRescrape]:
    """Build EmitRescrape from a tool call OR plain-JSON content (some models emit JSON despite
    tool_choice='any')."""
    for tc in getattr(message, "tool_calls", None) or []:
        if tc.get("name") == "EmitRescrape":
            try:
                return EmitRescrape(**tc["args"])
            except (TypeError, ValueError) as e:
                logger.warning("EmitRescrape tool args invalid: %s", e)
                return None
    content = getattr(message, "content", None)
    if isinstance(content, str) and content.strip():
        try:
            parsed = json.loads(content)
        except (json.JSONDecodeError, TypeError):
            return None
        if isinstance(parsed, dict) and "outcome" in parsed:
            try:
                return EmitRescrape(**parsed)
            except (TypeError, ValueError) as e:
                logger.debug("Plain-JSON not EmitRescrape-shaped: %s", e)
    return None


def call_model(state: RescraperState, config: RunnableConfig) -> dict:
    budget, model_override, guidance_key = _tier_settings(state, config)
    used = _credits_used(state.get("messages", []))
    available_tools = [EmitRescrape] if used >= budget else [*SCRAPER_TOOLS, EmitRescrape]

    configurable = Configuration.from_runnable_config(config)
    model_config = dict(configurable.rescraper_model)
    if model_override:
        model_config["model"] = model_override
    api_key = os.environ.get("OPENROUTER_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if api_key:
        model_config["api_key"] = api_key

    model = init_chat_model(**model_config).bind_tools(available_tools, tool_choice="any")

    today = state.get("today") or datetime.date.today().isoformat()
    guidance = BUDGET_GUIDANCE.get(guidance_key, BUDGET_GUIDANCE[_DEFAULT_TIER]).replace(
        "{BUDGET}", str(budget)
    )
    system_prompt = RESCRAPER_SYSTEM_PROMPT.replace("{BUDGET_GUIDANCE}", guidance)
    sources = state.get("sources") or []
    instruction = (
        RESCRAPER_INSTRUCTION_PROMPT.replace("{TODAY}", today)
        .replace("{NAME}", str(state.get("name") or ""))
        .replace("{ORGANIZATION}", str(state.get("organization") or ""))
        .replace("{DATASET}", str(state.get("dataset") or ""))
        .replace("{DESCRIPTION}", str(state.get("existing_description") or "")[:_DESCRIPTION_CAP])
        .replace("{CHANGES}", _fmt_changes(sources))
        .replace("{SOURCE_TEXT}", _fmt_source_text(sources))
        .replace("{SOURCES}", _fmt_sources(state.get("all_sources") or []))
    )

    all_messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=instruction),
        *state.get("messages", []),
    ]
    logger.info(
        "rescraper call_model: program=%s tier=%s model=%s; %d/%d credit(s) used; offering %d tool(s)",
        state.get("program_id"), guidance_key, model_config.get("model"), used, budget,
        len(available_tools),
    )
    response = model.invoke(all_messages)
    return {"messages": [response]}


def run_tools(state: RescraperState, config: RunnableConfig) -> dict:
    """Budget-aware tool node (mirrors the scraper): executes fetch tool calls, refuses any beyond
    the tier budget with a nudge instead of calling ScrapeGraph."""
    budget = _tier_settings(state, config)[0]
    messages = state["messages"]
    last = messages[-1]
    remaining = max(0, budget - _credits_used(messages[:-1]))

    out = []
    for tc in getattr(last, "tool_calls", None) or []:
        name, args, call_id = tc.get("name"), tc.get("args", {}), tc.get("id")
        if name not in _TOOLS_BY_NAME:
            out.append(ToolMessage(content=f"Unknown tool '{name}'.", tool_call_id=call_id))
            continue
        cost = _FETCH_COST.get(name, 1)
        if remaining <= 0:
            out.append(ToolMessage(content=_BUDGET_EXCEEDED_MSG, tool_call_id=call_id))
            continue
        if cost > remaining:
            out.append(ToolMessage(content=_budget_too_low_msg(cost, remaining), tool_call_id=call_id))
            continue
        remaining -= cost
        try:
            result = _TOOLS_BY_NAME[name].invoke(args)
        except Exception as err:  # noqa: BLE001 - surface to the agent
            result = f"{name} failed: {type(err).__name__}: {err}"
        out.append(ToolMessage(content=str(result), tool_call_id=call_id))
    return {"messages": out}


def should_continue(state: RescraperState) -> str:
    last = state["messages"][-1]
    if _extract_rescrape(last) is not None:
        return "validate"
    return "continue"


def validate(state: RescraperState) -> dict:
    """Terminal: extract the EmitRescrape and drop any add/replace reference URL that is unreachable
    (probe — reuses the scraper's ``url_validation``: a URL the agent *fetched* is trusted; an
    unmatched one is probed and dropped ONLY on a hard 404/410). No hallucinated link can be
    applied. Then store the (sanitised) answer as the agent response."""
    emitted = _extract_rescrape(state["messages"][-1])
    if emitted is None:
        raise ValueError("validate reached without a recoverable EmitRescrape answer")

    new_urls = [s.url for s in emitted.add_sources] + [r.new.url for r in emitted.replace_sources]
    if new_urls:
        from src.freshness.worker import make_client

        fetched_norm = {urlval._norm_url(u) for u in urlval.fetched_ok_urls(state.get("messages", []))}
        dead: set = set()
        client = make_client()
        try:
            probe = urlval.make_probe(client)
            for u in new_urls:
                n = urlval._norm_url(u)
                if n in fetched_norm or n in dead:
                    continue
                if probe(u) == "dead":
                    dead.add(n)
        finally:
            client.close()
        if dead:
            emitted = emitted.model_copy(update={
                "add_sources": [s for s in emitted.add_sources if urlval._norm_url(s.url) not in dead],
                "replace_sources": [r for r in emitted.replace_sources if urlval._norm_url(r.new.url) not in dead],
            })
            logger.info("rescraper validate: dropped %d unreachable reference URL(s): %s", len(dead), dead)
    return {"agent_response": emitted}


builder = StateGraph(state_schema=RescraperState, config_schema=Configuration)
builder.add_node("call_model", call_model)
builder.add_node("tools", run_tools)
builder.add_node("validate", validate)

builder.add_edge(START, "call_model")
builder.add_conditional_edges("call_model", should_continue, {"validate": "validate", "continue": "tools"})
builder.add_edge("tools", "call_model")
builder.add_edge("validate", END)

graph = builder.compile()

__all__ = ["graph"]
