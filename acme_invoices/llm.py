"""Connection to Grok through the OpenAI-compatible Responses API."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

import openai
from pydantic import BaseModel, ValidationError

from .config import Settings

T = TypeVar("T", bound=BaseModel)


class ModelError(Exception):
    """The model could not be reached or did not return a usable answer."""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict
    run: Callable[..., Any]


@dataclass
class Usage:
    calls: int = 0
    tokens: int = 0


class Model(Protocol):
    usage: Usage

    def ask(
        self,
        instructions: str,
        content: str,
        schema: type[T],
        tools: list[Tool] | None = None,
        effort: str = "low",
        on_tool: Callable[[str, dict, Any], None] | None = None,
    ) -> T: ...


class GrokModel:
    def __init__(self, settings: Settings):
        self.usage = Usage()
        self._model = settings.model
        self._max_tool_calls = settings.policy.max_tool_calls
        self._client = openai.OpenAI(
            api_key=settings.api_key,
            base_url=settings.base_url,
            timeout=settings.timeout_seconds,
            max_retries=2,
        )

    def ask(self, instructions, content, schema, tools=None, effort="low", on_tool=None):
        """Get a schema-checked answer, running tool calls and one format repair if needed."""
        tools = tools or []
        by_name = {tool.name: tool for tool in tools}
        conversation: list[dict] = [{"role": "user", "content": content}]
        tool_calls = 0
        repaired = False

        while True:
            offered = tools if tool_calls < self._max_tool_calls else []
            response = self._create(instructions, conversation, schema, offered, effort)
            conversation += [item.model_dump(exclude_none=True) for item in response.output]
            calls = [item for item in response.output if item.type == "function_call"]
            if calls:
                if not offered:
                    raise ModelError("The model kept calling tools past the limit.")
                for call in calls:
                    tool_calls += 1
                    conversation.append(self._run_tool(call, by_name, on_tool))
                continue
            try:
                return schema.model_validate_json(response.output_text)
            except ValidationError as error:
                if repaired:
                    raise ModelError("The model's answer did not match the schema.") from error
                repaired = True
                conversation.append(
                    {"role": "user", "content": f"That did not match the schema. Fix it:\n{error}"}
                )

    def _create(self, instructions, conversation, schema, tools, effort):
        try:
            response = self._client.responses.create(
                model=self._model,
                instructions=instructions,
                input=conversation,
                reasoning={"effort": effort},
                text={
                    "format": {
                        "type": "json_schema",
                        "name": schema.__name__,
                        "schema": schema.model_json_schema(),
                        "strict": True,
                    }
                },
                tools=[
                    {
                        "type": "function",
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                        "strict": True,
                    }
                    for tool in tools
                ],
            )
        except openai.OpenAIError as error:
            raise ModelError(f"{type(error).__name__}: {error}") from error
        self.usage.calls += 1
        self.usage.tokens += response.usage.total_tokens if response.usage else 0
        return response

    @staticmethod
    def _run_tool(call, by_name: dict[str, Tool], on_tool) -> dict:
        try:
            arguments = json.loads(call.arguments or "{}")
            result = by_name[call.name].run(**arguments)
        except (KeyError, TypeError, ValueError) as error:
            arguments, result = {}, {"error": f"{type(error).__name__}: {error}"}
        if on_tool:
            on_tool(call.name, arguments, result)
        return {
            "type": "function_call_output",
            "call_id": call.call_id,
            "output": json.dumps(result, default=str),
        }
