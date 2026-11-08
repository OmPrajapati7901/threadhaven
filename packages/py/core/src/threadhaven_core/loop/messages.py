"""ChatMessage <-> LangChain messages. Checkpoints and the history keep ChatMessage; the graph
state and the chat model take LangChain messages.

Arguments that parse to a JSON object become ``tool_calls`` (``args`` a dict, written back with
``json.dumps``); any other text stays raw in ``invalid_tool_calls``, so the registry answers it
``ok=False`` as bad arguments. LangChain keeps the two lists apart, so the valid calls come first.
"""

import json
from collections.abc import Sequence
from typing import cast

from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    BaseMessage,
    HumanMessage,
    InvalidToolCall,
    SystemMessage,
    ToolMessage,
)
from langchain_core.messages import ToolCall as LangChainToolCall
from langchain_core.messages.tool import invalid_tool_call, tool_call

from threadhaven_contracts.model_io import ChatMessage, ToolCall


def to_langchain(messages: Sequence[ChatMessage]) -> list[AnyMessage]:
    return [_to_langchain(message) for message in messages]


def from_langchain(messages: Sequence[BaseMessage]) -> list[ChatMessage]:
    return [_from_langchain(message) for message in messages]


def _to_langchain(message: ChatMessage) -> AnyMessage:
    match message.role:
        case "system":
            return SystemMessage(content=message.content)
        case "user":
            return HumanMessage(content=message.content)
        case "tool":
            return ToolMessage(content=message.content, tool_call_id=message.tool_call_id or "")
        case "assistant":
            valid: list[LangChainToolCall] = []
            invalid: list[InvalidToolCall] = []
            for call in message.tool_calls:
                args = _object_or_none(call.arguments_json)
                if args is None:
                    invalid.append(
                        invalid_tool_call(
                            name=call.name, args=call.arguments_json, id=call.id, error=None
                        )
                    )
                else:
                    valid.append(tool_call(name=call.name, args=args, id=call.id))
            return AIMessage(content=message.content, tool_calls=valid, invalid_tool_calls=invalid)


def _object_or_none(arguments_json: str) -> dict[str, object] | None:
    try:
        parsed: object = json.loads(arguments_json)
    except ValueError:
        return None
    return cast(dict[str, object], parsed) if isinstance(parsed, dict) else None


def _from_langchain(message: BaseMessage) -> ChatMessage:
    match message:
        case SystemMessage():
            return ChatMessage(role="system", content=message.text)
        case HumanMessage():
            return ChatMessage(role="user", content=message.text)
        case ToolMessage():
            return ChatMessage(role="tool", content=message.text, tool_call_id=message.tool_call_id)
        case AIMessage():
            calls = [
                ToolCall(
                    id=call["id"] or "", name=call["name"], arguments_json=json.dumps(call["args"])
                )
                for call in message.tool_calls
            ]
            calls += [
                ToolCall(
                    id=call["id"] or "", name=call["name"] or "", arguments_json=call["args"] or ""
                )
                for call in message.invalid_tool_calls
            ]
            return ChatMessage(role="assistant", content=message.text, tool_calls=calls)
        case _:
            raise ValueError(f"unsupported message type: {message.type}")
