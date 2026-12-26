"""Provider interface + shared message types.

One abstraction, three real backends (Groq / Ollama / OpenAI) that happen to
share the OpenAI-compatible chat/completions shape, plus a ScriptedProvider
for deterministic tests. Keep the surface narrow: one method, one return type.
"""
from __future__ import annotations

from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel

MessageRole = Literal["system", "user", "assistant", "tool"]


class Message(BaseModel):
    role: MessageRole
    content: str
    # Optional image inputs for vision calls, as data URLs
    # ("data:image/png;base64,...."). Empty for the text-only path, which is
    # every call except the vision locator. `content` stays a plain string; the
    # provider assembles the multimodal wire format only when this is non-empty.
    images: list[str] = []


class CompletionResult(BaseModel):
    content: str
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    model: str = ""
    finish_reason: str = ""
    provider: str = ""


@runtime_checkable
class Provider(Protocol):
    name: str
    model: str

    async def complete(
        self,
        messages: list[Message],
        *,
        json: bool = False,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> CompletionResult: ...
