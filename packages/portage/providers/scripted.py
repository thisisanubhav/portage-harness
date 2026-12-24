"""ScriptedProvider: deterministic, in-process, free.

Used for pytest and CI. Takes either a list of pre-canned responses or a
callable that gets the message history and returns the next content.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator

from portage.providers.base import CompletionResult, Message

Script = list[str] | Callable[[list[Message]], str]


class ScriptEnded(RuntimeError):
    """Raised when a list-based script runs out of responses."""


class ScriptedProvider:
    name: str = "scripted"
    model: str = "scripted"

    def __init__(self, script: Script, *, model: str = "scripted") -> None:
        self.model = model
        self._iter: Iterator[str] | None = iter(script) if isinstance(script, list) else None
        self._fn: Callable[[list[Message]], str] | None = script if callable(script) else None
        self.calls: list[list[Message]] = []

    async def complete(
        self,
        messages: list[Message],
        *,
        json: bool = False,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> CompletionResult:
        self.calls.append(list(messages))
        try:
            content = self._fn(messages) if self._fn else next(self._iter)  # type: ignore[arg-type]
        except StopIteration as e:
            raise ScriptEnded("scripted provider ran out of responses") from e
        return CompletionResult(
            content=content,
            input_tokens=sum(len(m.content) for m in messages) // 4,  # rough char-based proxy
            output_tokens=len(content) // 4,
            latency_ms=0,
            model=self.model,
            finish_reason="stop",
            provider=self.name,
        )
