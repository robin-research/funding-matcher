from langchain.chat_models.base import init_chat_model
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from src.tools.geolocation.nuts_tool import make_nuts_tool

from dotenv import load_dotenv

from models.model_render.extracted_project import ExtractedProject
from models.model_render.model_to_json import prompt_schema

from src.assistants.extractor.configuration import Configuration
from src.assistants.extractor.prompts import (
    EXTRACTOR_SYSTEM_PROMPT,
    EXTRACTOR_INSTRUCTION_PROMPT,
)
from src.assistants.extractor.state import AgentState
import logging
import datetime

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

load_dotenv(override=True)


# Geolocation config is bound to the tool (ToolNode runs tools on another thread).
get_nuts_details = make_nuts_tool(Configuration().geolocation)
tools = [get_nuts_details, ExtractedProject]


def call_model(state: AgentState, config: RunnableConfig) -> AgentState:
    try:
        logging.info("=== call_model START ===")
        configurable = Configuration.from_runnable_config(config)

        # Generate schema for ExtractedProject with extractor-specific field descriptions
        logging.info("Generating ExtractedProject schema")
        project_schema_json = prompt_schema(ExtractedProject, "extractor")
        logging.debug(f"Schema JSON length: {len(project_schema_json)} characters")

        # After the NUTS tool has been called at least once, only offer ExtractedProject
        # to prevent the model from looping on get_nuts_details indefinitely.
        nuts_calls = sum(
            1 for msg in state["messages"]
            if hasattr(msg, "tool_calls") and any(
                tc.get("name") == "get_nuts_details" for tc in (msg.tool_calls or [])
            )
        )
        available_tools = [ExtractedProject] if nuts_calls >= 1 else tools

        # Bind tools to model
        logging.info(f"Binding {len(available_tools)} tools to model")
        logging.debug(
            f"Tool names: {[t.name if hasattr(t, 'name') else str(t) for t in available_tools]}"
        )

        # Prepare model config with API key from environment
        import os

        model_config = dict(configurable.extractor_model)
        # Use OPENROUTER_API_KEY if available, otherwise fall back to OPENAI_API_KEY
        api_key = os.environ.get("OPENROUTER_API_KEY") or os.environ.get(
            "OPENAI_API_KEY"
        )
        if api_key:
            model_config["api_key"] = api_key

        model_with_tools = init_chat_model(**model_config).bind_tools(
            available_tools, tool_choice="any"
        )
        logging.info("Tools bound successfully")

        # Build the message list: prepend system and instruction prompts, then include state messages
        # Use string replacement instead of .format() to avoid conflicts with JSON braces
        system_prompt_content = EXTRACTOR_SYSTEM_PROMPT.replace(
            "{PROJECT_SCHEMA_JSON}", project_schema_json
        )
        instruction_prompt_content = EXTRACTOR_INSTRUCTION_PROMPT.replace(
            "{TODAY}", datetime.date.today().isoformat()
        ).replace("{PROJECT_TEXT}", state["messages"][0].content)

        prompt_messages = [
            SystemMessage(content=system_prompt_content),
            HumanMessage(content=instruction_prompt_content),
        ]

        # Ensure existing conversation/history is preserved after prompts
        all_messages = prompt_messages + state["messages"][1:]
        logging.info(f"Invoking model with {len(all_messages)} messages")

        response = model_with_tools.invoke(all_messages)
        # A provider-side failure (e.g. Gemini's MALFORMED_FUNCTION_CALL) comes back as an empty
        # message with finish_reason="error". Fail fast: routed onward it would bounce between
        # call_model and tools until the recursion limit, burning a model call per step.
        if (
            not getattr(response, "tool_calls", None)
            and (response.response_metadata or {}).get("finish_reason") == "error"
        ):
            raise RuntimeError(
                f"provider returned finish_reason='error' with no output "
                f"(model={model_config.get('model')})"
            )
        logging.info("Model invocation successful")
        logging.info("=== call_model END ===")

        return {"messages": [response]}

    except KeyError as e:
        logging.error(f"Configuration error in call_model: {e}", exc_info=True)
        raise ValueError(f"Invalid state or configuration: {e}")
    except Exception as e:
        logging.error(f"LLM invocation failed in call_model: {e}", exc_info=True)
        raise RuntimeError(f"Extraction model failed: {e}")


def respond(state: AgentState):
    try:
        # Validate state before accessing
        if not state.get("messages"):
            raise ValueError("No messages in state")

        last_message = state["messages"][-1]

        # Bounds checking: ensure tool_calls exists and has items
        if not hasattr(last_message, "tool_calls") or not last_message.tool_calls:
            raise ValueError("Expected tool_calls in last message but found none")

        if len(last_message.tool_calls) == 0:
            raise ValueError("tool_calls list is empty")

        # Safe access after validation
        nuts_tool_call = last_message.tool_calls[0]

        # Validate tool call structure
        if not isinstance(nuts_tool_call, dict):
            raise ValueError(f"Expected dict for tool_call, got {type(nuts_tool_call)}")

        if "args" not in nuts_tool_call:
            raise ValueError("Tool call missing 'args' field")

        if "id" not in nuts_tool_call:
            raise ValueError("Tool call missing 'id' field")

        # Construct the final answer from the arguments of the last tool call
        response = ExtractedProject(**nuts_tool_call["args"])

        tool_message = {
            "type": "tool",
            "content": "Here is your structured response",
            "tool_call_id": nuts_tool_call["id"],
        }
        # We return the final answer
        return {"agent_response": response, "messages": [tool_message]}

    except (KeyError, IndexError, AttributeError, TypeError) as e:
        logging.error(f"Error in respond function: {e}")
        raise ValueError(f"Failed to construct response from tool call: {e}")
    except Exception as e:
        logging.error(f"Unexpected error in respond: {e}")
        raise


def should_continue(state: AgentState):
    try:
        messages = state["messages"]
        last_message = messages[-1]

        # Bounds checking: ensure tool_calls exists
        if not hasattr(last_message, "tool_calls") or not last_message.tool_calls:
            # Fallback: Check if model returned ExtractedProject as plain JSON
            # This happens with gpt-oss-120b which has weak tool calling support
            if hasattr(last_message, "content") and last_message.content:
                try:
                    import json
                    parsed = json.loads(last_message.content)

                    if isinstance(parsed, dict):
                        # Validate against ExtractedProject schema
                        try:
                            validated = ExtractedProject(**parsed)

                            logging.info(
                                "Model returned structured output as plain JSON instead of tool call. "
                                "Converting to tool call format (this is normal for some providers)."
                            )

                            # Convert to tool call format
                            from langchain_core.messages import AIMessage
                            tool_call = {
                                "name": "ExtractedProject",
                                "args": validated.model_dump(),
                                "id": f"call_{hash(last_message.content) % 10**16}",
                                "type": "tool_call"
                            }

                            # Replace message with proper tool call
                            fixed_message = AIMessage(content="", tool_calls=[tool_call])
                            state["messages"][-1] = fixed_message

                            return "respond"

                        except (TypeError, ValueError) as validation_error:
                            logging.debug(
                                f"JSON doesn't match ExtractedProject schema: {validation_error}"
                            )
                            pass

                except (json.JSONDecodeError, TypeError) as e:
                    logging.debug(f"Content is not parseable JSON: {e}")
                    pass

            logging.warning("No tool_calls in last message, continuing to tools")
            return "continue"

        # If there is only one tool call and it is the response tool call we respond to the user
        if (
            len(last_message.tool_calls) == 1
            and last_message.tool_calls[0]["name"] == "ExtractedProject"
        ):
            return "respond"
        # Otherwise we will use the tool node again
        else:
            return "continue"

    except Exception as e:
        logging.error(f"Error in should_continue: {e}")
        # Default to continue on error to avoid stopping the graph
        return "continue"


builder = StateGraph(
    state_schema=AgentState,
    config_schema=Configuration,
)

builder.add_node("call_model", call_model)
builder.add_node("respond", respond)
builder.add_node("tools", ToolNode(tools))

builder.add_edge(START, "call_model")
builder.add_conditional_edges(
    "call_model", should_continue, {"respond": "respond", "continue": "tools"}
)
builder.add_edge("tools", "call_model")
builder.add_edge("respond", END)

graph = builder.compile()

__all__ = ["graph"]
