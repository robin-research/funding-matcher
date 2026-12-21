from langchain.chat_models.base import init_chat_model
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from src.tools.geolocation.nuts_tool import make_nuts_tool

from dotenv import load_dotenv

from src.assistants.formalizer.configuration import Configuration
from src.assistants.formalizer.prompts import (
    FORMALIZER_SYSTEM_PROMPT,
    FORMALIZER_INSTRUCTION_PROMPT,
)
from src.assistants.formalizer.state import OverallState, InputState, OutputState
from models.model_render.model_to_json import schema_to_json, prompt_schema
from models.project import Project
from models.eligibility import EligibilityResult
from src.assistants.formalizer.structured_output import FormalizerStructuredOutput
from src.validation.code_validator import CodeValidator
from typing import Literal

import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

load_dotenv(override=True)

# Initialize validator once at module level for efficiency
_code_validator = CodeValidator()

# Generate schemas once at module level to avoid repeated computation
_project_schema_json = prompt_schema(Project, "formalizer")
_eligibility_schema_json = schema_to_json(EligibilityResult)


# Geolocation config is bound to the tool (ToolNode runs tools on another thread).
get_nuts_details = make_nuts_tool(Configuration().geolocation)
tools = [get_nuts_details, FormalizerStructuredOutput]


def _tier_settings(configurable: Configuration) -> dict:
    """Settings for the program's tier: {model_overrides, max_retries}.

    Falls back to 'sparsam' (the floor == current behaviour) for an unknown/unset tier.
    """
    tiers = configurable.formalizer_tiers or {}
    tier = (configurable.tier or "sparsam").lower()
    return tiers.get(tier) or tiers.get("sparsam") or {}


def initialize_messages(state: OverallState, config: RunnableConfig) -> dict:
    """Initialize the conversation with system prompt and user request."""
    configurable = Configuration.from_runnable_config(config)
    tier = _tier_settings(configurable)
    max_retries = int(tier.get("max_retries", configurable.max_retries))

    system_message = SystemMessage(content=FORMALIZER_SYSTEM_PROMPT)

    user_message = HumanMessage(
        content=FORMALIZER_INSTRUCTION_PROMPT.format(
            PROJECT_SCHEMA_JSON=_project_schema_json,
            ELIGIBILITY_SCHEMA_JSON=_eligibility_schema_json,
            specification=state.specification,
        )
    )

    logging.info(
        "Initialized conversation (tier=%s, max_retries=%d)", configurable.tier, max_retries
    )
    return {"messages": [system_message, user_message], "retry_count": 0, "max_retries": max_retries}


def call_model(state: OverallState, config: RunnableConfig) -> dict:
    """Call the LLM with the current message history.

    The model may call get_nuts_details to look up region codes before
    submitting the final code via FormalizerStructuredOutput.
    """
    try:
        configurable = Configuration.from_runnable_config(config)

        import os

        # Tier's model_overrides are shallow-merged over the base formalizer_model:
        # temperature/timeout/base_url inherit; model + max_tokens + provider routing
        # are replaced (Sparsam overrides nothing → today's gpt-oss-120b).
        tier = _tier_settings(configurable)
        model_config = {**dict(configurable.formalizer_model), **(tier.get("model_overrides") or {})}
        api_key = os.environ.get("OPENROUTER_API_KEY") or os.environ.get(
            "OPENAI_API_KEY"
        )
        if api_key:
            model_config["api_key"] = api_key

        model = init_chat_model(**model_config).bind_tools(tools, tool_choice="any")

        attempt_num = state.retry_count + 1
        logging.info(
            "Invoking model (attempt %d, %d messages)",
            attempt_num,
            len(state.messages),
        )

        response = model.invoke(state.messages)
        logging.info("Model invocation successful")

        # Fallback: some models (e.g. gpt-oss-120b) emit Python code as plain text
        # instead of calling FormalizerStructuredOutput despite tool_choice="any".
        # Detect this and synthesize the tool call so the rest of the graph works normally.
        if not getattr(response, "tool_calls", None) and getattr(response, "content", None):
            content = response.content
            stripped = content.strip()
            if stripped.startswith("```"):
                lines = stripped.splitlines()
                end = len(lines) - 1 if lines[-1].strip() == "```" else len(lines)
                stripped = "\n".join(lines[1:end])
            if "def check_eligibility" in stripped:
                logging.info(
                    "Model returned Python code as plain text instead of a tool call. "
                    "Converting to FormalizerStructuredOutput tool call "
                    "(this is normal for models with weak tool-calling support)."
                )
                tool_call = {
                    "name": "FormalizerStructuredOutput",
                    "args": {"code": stripped},
                    "id": f"call_{hash(content) % 10 ** 16}",
                    "type": "tool_call",
                }
                response = AIMessage(content="", tool_calls=[tool_call])

        return {"messages": [response]}

    except Exception as e:
        logging.exception("Error in call_model node: %s", e)
        error_message = AIMessage(
            content=f"I encountered an error: {type(e).__name__}: {str(e)}"
        )
        return {
            "messages": [error_message],
            "code": "",
            "validation_passed": False,
            "validation_errors": [
                f"Code generation failed: {type(e).__name__}: {str(e)}"
            ],
        }


def should_continue(
    state: OverallState,
) -> Literal["respond", "tools", "validate"]:
    """Route after call_model.

    - FormalizerStructuredOutput tool call → respond (extract code)
    - get_nuts_details tool call → tools (execute lookup, loop back)
    - No tool calls but content has Python code → synthesize tool call, respond
    - No tool calls (error) → validate (will fail and repair/end)
    """
    last_message = state.messages[-1]

    if not hasattr(last_message, "tool_calls") or not last_message.tool_calls:
        logging.warning("No tool_calls in last message, routing to validate")
        return "validate"

    if any(
        tc["name"] == "FormalizerStructuredOutput"
        for tc in last_message.tool_calls
    ):
        return "respond"

    return "tools"


def respond(state: OverallState) -> dict:
    """Extract generated code from the FormalizerStructuredOutput tool call."""
    try:
        last_message = state.messages[-1]
        formalizer_call = next(
            tc
            for tc in last_message.tool_calls
            if tc["name"] == "FormalizerStructuredOutput"
        )

        output = FormalizerStructuredOutput(**formalizer_call["args"])
        code = output.code

        if not code or not code.strip():
            logging.error("FormalizerStructuredOutput returned empty code")
            raise ValueError("Empty code returned")

        attempt_num = state.retry_count + 1
        logging.info(
            "Code extracted from tool call (attempt %d, %d chars)",
            attempt_num,
            len(code),
        )

        # Add tool response so conversation history stays valid for repair loop
        tool_message = {
            "type": "tool",
            "content": "Code submitted for validation.",
            "tool_call_id": formalizer_call["id"],
        }

        return {"code": code, "messages": [tool_message]}

    except Exception as e:
        logging.exception("Error in respond node: %s", e)
        return {
            "code": "",
            "validation_passed": False,
            "validation_errors": [
                f"Failed to extract code from tool call: {type(e).__name__}: {str(e)}"
            ],
        }


def validate(state: OverallState, config: RunnableConfig) -> dict:
    """Validate the generated code using CodeValidator."""
    try:
        validation_result = _code_validator.validate(state.code)

        attempt_num = state.retry_count + 1
        logging.info(
            "Validation result (attempt %d): passed=%s, errors=%d, warnings=%d",
            attempt_num,
            validation_result.passed,
            len(validation_result.errors),
            len(validation_result.warnings),
        )

        return {
            "validation_passed": validation_result.passed,
            "validation_errors": validation_result.errors,
            "validation_warnings": validation_result.warnings,
        }

    except Exception as e:
        logging.exception("Error in validate node: %s", e)
        return {
            "validation_passed": False,
            "validation_errors": [
                f"Validation system error: {type(e).__name__}: {str(e)}"
            ],
            "validation_warnings": [],
        }


def check_validation(state: OverallState) -> Literal["repair", "end"]:
    """Decide whether to repair the code or end the graph."""
    if state.validation_passed:
        logging.info(
            "Validation passed on attempt %d, ending graph successfully",
            state.retry_count + 1,
        )
        return "end"

    if state.retry_count >= state.max_retries:
        logging.warning(
            "Validation failed after %d attempts (max: %d), ending with errors: %s",
            state.retry_count,
            state.max_retries,
            "; ".join(state.validation_errors[:3]),
        )
        return "end"

    logging.info(
        "Validation failed on attempt %d/%d, attempting repair",
        state.retry_count + 1,
        state.max_retries,
    )
    return "repair"


def repair(state: OverallState, config: RunnableConfig) -> dict:
    """Add validation errors to conversation and request repair."""
    try:
        feedback_parts = []

        if state.validation_errors:
            errors_text = "\n".join(f"  - {error}" for error in state.validation_errors)
            feedback_parts.append(f"**Validation Errors:**\n{errors_text}")

        if state.validation_warnings:
            warnings_text = "\n".join(
                f"  - {warning}" for warning in state.validation_warnings
            )
            feedback_parts.append(f"**Warnings:**\n{warnings_text}")

        feedback_content = "\n\n".join(feedback_parts)

        repair_message = HumanMessage(
            content=f"""The code you generated has validation issues. Please fix them and provide the corrected code.

{feedback_content}

Please generate the corrected `check_eligibility` function following all the rules from the system prompt."""
        )

        new_retry_count = state.retry_count + 1
        logging.info(
            "Added validation feedback to conversation (retry %d/%d)",
            new_retry_count,
            state.max_retries,
        )

        return {"messages": [repair_message], "retry_count": new_retry_count}

    except Exception as e:
        logging.exception(
            "Error in repair node (retry %d): %s", state.retry_count + 1, e
        )
        new_retry_count = state.retry_count + 1
        error_message = HumanMessage(
            content=f"I encountered an error while processing your feedback: {str(e)}"
        )
        return {
            "messages": [error_message],
            "retry_count": new_retry_count,
            "validation_passed": False,
            "validation_errors": state.validation_errors
            + [f"Repair failed: {type(e).__name__}: {str(e)}"],
        }


# Build the graph
builder = StateGraph(
    state_schema=OverallState,
    input=InputState,
    output=OutputState,
    config_schema=Configuration,
)

# Add nodes
builder.add_node("initialize_messages", initialize_messages)
builder.add_node("call_model", call_model)
builder.add_node("tools", ToolNode([get_nuts_details]))  # NUTS lookup only
builder.add_node("respond", respond)
builder.add_node("validate", validate)
builder.add_node("repair", repair)

# Add edges
builder.add_edge(START, "initialize_messages")
builder.add_edge("initialize_messages", "call_model")
builder.add_conditional_edges(
    "call_model",
    should_continue,
    {
        "respond": "respond",
        "tools": "tools",
        "validate": "validate",  # error fallthrough
    },
)
builder.add_edge("tools", "call_model")  # NUTS result → back to model
builder.add_edge("respond", "validate")
builder.add_conditional_edges(
    "validate",
    check_validation,
    {
        "repair": "repair",
        "end": END,
    },
)
builder.add_edge("repair", "call_model")

# Compile the graph
graph = builder.compile()
