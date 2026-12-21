from typing import Literal

from langgraph.graph import MessagesState


AdvisorScenario = Literal["clarify_fit", "project_chat"]


class AdvisorState(MessagesState):
    """Chat state for the Advisor agent.

    The scenario hint lets `call_model` pick the right system prompt on the
    first turn; on subsequent turns the system message is already in the
    checkpointed history so we keep using it.
    """

    scenario: AdvisorScenario
