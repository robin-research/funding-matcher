"""LangGraph scraper agent.

Mirrors the extractor's shape: a ReAct loop (``call_model`` ⇄ ``tools``) that ends by
calling a structured-output tool (``EmitPrograms``) whose args become the final answer
(``respond``). Scraping-specific hardening:

* **Hard fetch budget.** ``call_model`` offers only ``EmitPrograms`` once the budget is
  spent, AND the custom ``run_tools`` node refuses over-budget fetches (returns a nudge
  instead of calling ScrapeGraph). So a weak tool-caller can't burn extra credits, and
  the structured answer is forced — the work-cap as a guarantee, not a prompt request.
* **gpt-oss-120b JSON fallback.** That model sometimes returns the structured object as
  plain-text JSON instead of a tool call. ``_extract_emit`` accepts either form, and
  both ``should_continue`` (routing) and ``respond`` (construction) use it — so no state
  mutation inside a routing function (which LangGraph does not persist).
"""

from __future__ import annotations

import datetime
import json
import logging
import os
from typing import Optional

from dotenv import load_dotenv
from langchain.chat_models.base import init_chat_model
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from src.assistants.scraper.configuration import Configuration
from src.assistants.scraper.prompts import (
    BUDGET_GUIDANCE,
    SCRAPER_INSTRUCTION_PROMPT,
    SCRAPER_SYSTEM_PROMPT,
)
from src.assistants.scraper.schema import EmitPrograms
from src.assistants.scraper.state import ScraperState
from src.assistants.scraper.tools import SCRAPER_TOOLS
from src.assistants.scraper import consistency
from src.assistants.scraper import url_validation as urlval

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

load_dotenv(override=True)

_TOOLS_BY_NAME = {t.name: t for t in SCRAPER_TOOLS}
_DEFAULT_BUDGET = 8
_DEFAULT_TIER = "standard"

# How many times the model may be handed dead reference URLs to fix before the
# validate node stops looping and just sanitizes what it has. One is plenty: a
# model that re-hallucinates after being told won't recover on a third try, and
# the backstop drops the dead URL anyway.
_MAX_URL_REPAIRS = int(os.environ.get("SCRAPER_MAX_URL_REPAIRS", 1))

# SGAI credit cost per tool. The budget is a *credit* budget, so the expensive
# server-side extraction (5×) draws down faster than a plain page fetch.
_FETCH_COST = {"scrape_page": 1, "extract_page": 5}

# Both refusals start with this marker so _credits_used can tell that a fetch was
# blocked (never executed) and must NOT count against the budget.
_BUDGET_MARKER = "FETCH_BUDGET"
_BUDGET_EXCEEDED_MSG = (
    "FETCH_BUDGET_EXCEEDED: budget spent — no more fetches. Call EmitPrograms now with the "
    "program(s) you have — use status 'partial' if details are incomplete."
)


def _budget_too_low_msg(cost: int, remaining: int) -> str:
    return (
        f"FETCH_BUDGET_INSUFFICIENT: this fetch costs {cost} credit(s) but only {remaining} "
        f"remain. Use scrape_page (1 credit) instead, or call EmitPrograms now."
    )


def _tier_settings(state: ScraperState, config: RunnableConfig):
    """Resolve (credit_budget, model_override, guidance_key) for the job's tier."""
    configurable = Configuration.from_runnable_config(config)
    tiers = configurable.scraper_tiers or {}
    tier = (state.get("tier") or _DEFAULT_TIER).lower()
    t = tiers.get(tier) or tiers.get(_DEFAULT_TIER) or {}
    budget = int(
        t.get("credit_budget", (configurable.scraper or {}).get("scrape_budget", _DEFAULT_BUDGET))
    )
    return budget, t.get("model"), t.get("guidance", _DEFAULT_TIER)


def _format_provided_urls(provided_urls) -> str:
    if not provided_urls:
        return "(keine — gib gave-up:no-content aus, falls nichts erreichbar ist)"
    lines = []
    for item in provided_urls:
        if isinstance(item, dict):
            url = item.get("url", "")
            # Optional curator hint (comment) or a role label, whichever is present.
            note = item.get("comment") or item.get("role")
            lines.append(f"- {url}" + (f" — {note}" if note else ""))
        else:
            lines.append(f"- {item}")
    return "\n".join(lines)


def _format_program_hint(hint) -> str:
    """The program's expected name, when the caller knows it (the harvested list gives one).

    It is the anchor for the repair procedure's „is this still the SAME program?" test after
    climbing a dead seed's parent path — without it the agent can only guess from the URL.
    Data, not instruction: the page is still the source of truth for every fact.
    """
    text = str(hint or "").strip()
    if not text:
        return "(nicht bekannt — leite den Namen aus der Seite ab)"
    return (
        f"Erwarteter Programmname (Hinweis der Quelle, KEINE Tatsache): „{text}\"\n"
        "Nutze ihn, um die richtige Seite wiederzuerkennen (z. B. nach einer Reparatur) und als "
        "Ausgangspunkt für `name`. Weicht der tatsächliche Titel auf der Seite ab, gilt die Seite."
    )


def _credits_used(messages) -> int:
    """Credits spent by fetches actually EXECUTED so far.

    A fetch that ``run_tools`` refused (over budget) still appears as a tool call on
    the AI message, but its ToolMessage carries the budget marker — those are skipped
    so a rejected (never-run, never-billed) call doesn't draw down the budget.
    """
    refused = {
        getattr(m, "tool_call_id", None)
        for m in messages
        if isinstance(getattr(m, "content", None), str) and m.content.startswith(_BUDGET_MARKER)
    }
    total = 0
    for msg in messages:
        for tc in getattr(msg, "tool_calls", None) or []:
            if tc.get("name") in _FETCH_COST and tc.get("id") not in refused:
                total += _FETCH_COST[tc["name"]]
    return total


def _extract_emit(message) -> Optional[EmitPrograms]:
    """Build EmitPrograms from a message, via tool call OR plain-JSON content."""
    for tc in getattr(message, "tool_calls", None) or []:
        if tc.get("name") == "EmitPrograms":
            try:
                return EmitPrograms(**tc["args"])
            except (TypeError, ValueError) as e:
                logging.warning("EmitPrograms tool args invalid: %s", e)
                return None

    content = getattr(message, "content", None)
    if isinstance(content, str) and content.strip():
        try:
            parsed = json.loads(content)
        except (json.JSONDecodeError, TypeError):
            return None
        if isinstance(parsed, list):
            parsed = {"programs": parsed}
        if isinstance(parsed, dict) and "programs" in parsed:
            try:
                return EmitPrograms(**parsed)
            except (TypeError, ValueError) as e:
                logging.debug("Plain-JSON not EmitPrograms-shaped: %s", e)
    return None


def call_model(state: ScraperState, config: RunnableConfig) -> dict:
    budget, model_override, guidance_key = _tier_settings(state, config)
    used = _credits_used(state.get("messages", []))
    # Once the credit budget is spent, offer ONLY the terminal tool → forces emit.
    available_tools = (
        [EmitPrograms] if used >= budget else [*SCRAPER_TOOLS, EmitPrograms]
    )

    configurable = Configuration.from_runnable_config(config)
    model_config = dict(configurable.scraper_model)
    if model_override:  # tier overrides only the model name; other settings inherit
        model_config["model"] = model_override
    api_key = os.environ.get("OPENROUTER_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if api_key:
        model_config["api_key"] = api_key

    model = init_chat_model(**model_config).bind_tools(
        available_tools, tool_choice="any"
    )

    today = state.get("extracted_at") or datetime.date.today().isoformat()
    guidance = BUDGET_GUIDANCE.get(guidance_key, BUDGET_GUIDANCE[_DEFAULT_TIER]).replace(
        "{BUDGET}", str(budget)
    )
    system_prompt = SCRAPER_SYSTEM_PROMPT.replace("{BUDGET_GUIDANCE}", guidance)
    instruction = (
        SCRAPER_INSTRUCTION_PROMPT.replace("{TODAY}", today)
        .replace("{DATASET}", str(state.get("dataset", "")))
        .replace("{PROGRAM_HINT}", _format_program_hint(state.get("program_hint")))
        .replace("{PROVIDED_URLS}", _format_provided_urls(state.get("provided_urls")))
    )

    all_messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=instruction),
        *state.get("messages", []),
    ]
    logging.info(
        "call_model: tier=%s model=%s; %d/%d credit(s) used; offering %d tool(s)",
        guidance_key, model_config.get("model"), used, budget, len(available_tools),
    )
    response = model.invoke(all_messages)
    return {"messages": [response]}


def run_tools(state: ScraperState, config: RunnableConfig) -> dict:
    """Budget-aware replacement for ToolNode.

    Executes the last AI message's fetch tool calls, but refuses any beyond the
    configured budget (returns a nudge instead of calling ScrapeGraph), so a model
    that ignores the restricted tool list can't run extra paid requests.
    """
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
        if cost > remaining:  # e.g. an extract (5) with only 1–4 credits left
            out.append(ToolMessage(content=_budget_too_low_msg(cost, remaining), tool_call_id=call_id))
            continue
        remaining -= cost
        try:
            result = _TOOLS_BY_NAME[name].invoke(args)
        except Exception as err:  # noqa: BLE001 - surface to the agent
            result = f"{name} failed: {type(err).__name__}: {err}"
        out.append(ToolMessage(content=str(result), tool_call_id=call_id))
    return {"messages": out}


def should_continue(state: ScraperState) -> str:
    last = state["messages"][-1]
    if _extract_emit(last) is not None:
        return "validate"
    if getattr(last, "tool_calls", None):
        return "continue"
    return "continue"


def _ack_tool_calls(last, emit_content: str) -> list:
    """Answer every tool call on ``last`` so the message history stays valid.

    The terminal ``EmitPrograms`` call carries ``emit_content`` (either the repair
    feedback or the final acknowledgement). Any *other* tool call the model bundled
    alongside it (rare under ``tool_choice='any'``) gets a short skip reply — an
    unanswered tool call would break the next ``call_model`` invocation on the
    repair path. If the answer arrived as plain JSON (no tool call), the feedback
    is delivered as a HumanMessage instead.
    """
    tcs = getattr(last, "tool_calls", None) or []
    if not tcs:
        return [HumanMessage(content=emit_content)]
    out = []
    for tc in tcs:
        if tc.get("name") == "EmitPrograms":
            out.append(ToolMessage(content=emit_content, tool_call_id=tc["id"]))
        else:
            out.append(ToolMessage(
                content="Übersprungen — zuerst die Referenz-URLs korrigieren.",
                tool_call_id=tc["id"],
            ))
    return out


def validate(state: ScraperState, config: RunnableConfig) -> dict:
    """Check emitted reference URLs for reachability before finalizing.

    Constrain against successfully-fetched URLs, probe the unmatched ones, and either
    hand the dead ones back to the model (one bounded repair round) or sanitize them
    away and finalize. See ``url_validation`` for the pure logic.
    """
    from src.freshness.worker import make_client

    last = state["messages"][-1]
    emitted = _extract_emit(last)
    if emitted is None:
        raise ValueError("validate reached without a recoverable EmitPrograms answer")

    fetched_ok = urlval.fetched_ok_urls(state.get("messages", []))
    client = make_client()
    try:
        dead = urlval.dead_refs(emitted.programs, urlval.make_probe(client))
    finally:
        client.close()
    # Drop any soft-404 URL from the trusted set so it's neither offered back to the
    # model as a "fetched" page nor used as a sanitize fallback.
    good_fetched = urlval.partition_fetched(fetched_ok, dead)

    repairs_used = state.get("url_repairs", 0) or 0
    if dead and repairs_used < _MAX_URL_REPAIRS:
        logging.info("validate: %d dead reference URL(s); repair round %d/%d: %s",
                     len(dead), repairs_used + 1, _MAX_URL_REPAIRS, dead)
        feedback = urlval.repair_message(dead, good_fetched)
        return {"messages": _ack_tool_calls(last, feedback), "url_repairs": repairs_used + 1}

    if dead:
        logging.info("validate: dropping %d still-dead reference URL(s) after repair: %s", len(dead), dead)
    sanitized = urlval.sanitize(emitted, dead, good_fetched)
    # Last: enforce the output's internal consistency in CODE (mirrors what apply_rescrape does
    # for the rescraper) — a success status with no description, a blank organization, duplicate
    # references or a confidence that outranks its own status are corrected downward, not trusted.
    final = consistency.enforce(sanitized)
    ack = _ack_tool_calls(last, f"Recorded {len(final.programs)} program(s).")
    return {"agent_response": final, "messages": ack}


def _after_validate(state: ScraperState) -> str:
    """Route to a repair round (back to the model) unless validate produced a final
    answer. ``agent_response`` is set only on the terminal (sanitize) branch."""
    return "done" if state.get("agent_response") is not None else "repair"


builder = StateGraph(state_schema=ScraperState, config_schema=Configuration)
builder.add_node("call_model", call_model)
builder.add_node("validate", validate)
builder.add_node("tools", run_tools)

builder.add_edge(START, "call_model")
builder.add_conditional_edges(
    "call_model", should_continue, {"validate": "validate", "continue": "tools"}
)
builder.add_edge("tools", "call_model")
builder.add_conditional_edges(
    "validate", _after_validate, {"repair": "call_model", "done": END}
)

graph = builder.compile()

__all__ = ["graph"]
