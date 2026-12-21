"""LangGraph chat agent for the Advisor.

ReAct-style loop with an empty tools list; web-search or URL-fetch tools can be
added without restructuring the graph. Persisted via in-process MemorySaver — sessions live for the
lifetime of the API process. Swap for a Postgres checkpointer when sessions
need to survive restarts.
"""

from __future__ import annotations

import logging
import os
from typing import List

from dotenv import load_dotenv
from langchain.chat_models.base import init_chat_model
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from src.assistants.advisor.configuration import Configuration
from src.assistants.advisor.state import AdvisorState

logger = logging.getLogger(__name__)

load_dotenv(override=True)


# Tools surface — intentionally empty. Web-search / URL-fetch tools would plug in here.
tools: List = []


def _build_model(config: RunnableConfig):
    configurable = Configuration.from_runnable_config(config)
    model_config = dict(configurable.advisor_model)
    api_key = os.environ.get("OPENROUTER_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if api_key:
        model_config["api_key"] = api_key
    model = init_chat_model(**model_config)
    if tools:
        model = model.bind_tools(tools)
    return model


def call_model(state: AdvisorState, config: RunnableConfig) -> dict:
    """Invoke the chat model with the conversation so far.

    The first turn's messages (SystemMessage with full context + initial
    HumanMessage) are composed by `service.start_session`. The checkpointer
    replays them on follow-up turns, so this node is intentionally thin.
    """
    try:
        model = _build_model(config)
        response = model.invoke(list(state["messages"]))
        return {"messages": [response]}
    except Exception as e:
        logger.exception("Advisor call_model failed: %s", e)
        raise


builder = StateGraph(state_schema=AdvisorState, config_schema=Configuration)
builder.add_node("call_model", call_model)
if tools:
    builder.add_node("tools", ToolNode(tools))
    builder.add_edge(START, "call_model")
    builder.add_conditional_edges("call_model", tools_condition)
    builder.add_edge("tools", "call_model")
else:
    builder.add_edge(START, "call_model")
    builder.add_edge("call_model", END)


_checkpointer = MemorySaver()
advisor_graph = builder.compile(checkpointer=_checkpointer)


__all__ = ["advisor_graph"]
