"""Provider tests. The OpenAI-compatible client is exercised against an
httpx mock transport so the test is fully offline and deterministic."""
from __future__ import annotations

import json

import httpx
import pytest

from portage.providers import (
    Message,
    OpenAICompatibleProvider,
    ProviderError,
    ScriptedProvider,
)
from portage.providers.scripted import ScriptEnded

pytestmark = pytest.mark.asyncio


def _ok_response(content: str, model: str = "test-model") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "cmpl_1",
            "model": model,
            "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 7},
        },
    )


async def test_openai_compat_roundtrip() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path.endswith("/chat/completions")
        body = json.loads(req.content)
        assert body["model"] == "test-model"
        assert body["messages"][0]["role"] == "user"
        return _ok_response("hello, world")

    transport = httpx.MockTransport(handler)
    p = OpenAICompatibleProvider(
        name="test", base_url="https://x.test/v1", api_key="k", model="test-model",
        transport=transport,
    )
    r = await p.complete([Message(role="user", content="ping")])
    assert r.content == "hello, world"
    assert r.input_tokens == 12
    assert r.output_tokens == 7
    assert r.provider == "test"
    assert r.model == "test-model"


async def test_openai_compat_sends_json_mode() -> None:
    seen: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.update(json.loads(req.content))
        return _ok_response("{}")

    transport = httpx.MockTransport(handler)
    p = OpenAICompatibleProvider(
        name="test", base_url="https://x.test/v1", api_key="k", model="test-model",
        transport=transport,
    )
    await p.complete([Message(role="user", content="x")], json=True)
    assert seen.get("response_format") == {"type": "json_object"}


async def test_openai_compat_raises_on_non_2xx() -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(429, text="rate limited"))
    p = OpenAICompatibleProvider(
        name="groq", base_url="https://x.test/v1", api_key="k", model="m",
        transport=transport,
    )
    with pytest.raises(ProviderError) as exc:
        await p.complete([Message(role="user", content="x")])
    assert exc.value.status == 429
    assert "rate limited" in exc.value.body


async def test_openai_compat_list_models() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path.endswith("/models")
        return httpx.Response(
            200, json={"data": [{"id": "llama-3.3-70b-versatile"}, {"id": "mixtral-8x7b"}]}
        )

    transport = httpx.MockTransport(handler)
    p = OpenAICompatibleProvider(
        name="groq", base_url="https://x.test/v1", api_key="k", model="m",
        transport=transport,
    )
    models = await p.list_models()
    assert "llama-3.3-70b-versatile" in models


async def test_scripted_list() -> None:
    s = ScriptedProvider(["one", "two"])
    r1 = await s.complete([Message(role="user", content="a")])
    r2 = await s.complete([Message(role="user", content="b")])
    assert r1.content == "one"
    assert r2.content == "two"
    assert len(s.calls) == 2
    with pytest.raises(ScriptEnded):
        await s.complete([Message(role="user", content="c")])


async def test_scripted_callable_sees_history() -> None:
    def respond(msgs: list[Message]) -> str:
        return f"saw {len(msgs)} messages, last={msgs[-1].content}"

    s = ScriptedProvider(respond)
    r = await s.complete([Message(role="user", content="hi")])
    assert r.content == "saw 1 messages, last=hi"


async def test_scripted_satisfies_provider_protocol() -> None:
    from portage.providers.base import Provider

    s = ScriptedProvider(["x"])
    # Protocol at runtime
    assert isinstance(s, Provider)
