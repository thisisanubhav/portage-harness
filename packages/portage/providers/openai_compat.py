"""One client that speaks the OpenAI-compatible chat/completions dialect.

Serves Groq (default), Ollama's /v1 shim, and OpenAI itself. The only thing
that varies is base_url + api_key + model. Which of those live where is in
portage.config.Settings.
"""
from __future__ import annotations

import time
from typing import Any

import httpx

from portage.providers.base import CompletionResult, Message


class ProviderError(RuntimeError):
    def __init__(self, provider: str, status: int | None, body: str) -> None:
        super().__init__(f"{provider} failed (status={status}): {body[:300]}")
        self.provider = provider
        self.status = status
        self.body = body


class OpenAICompatibleProvider:
    """A thin, retry-free client. Retries live higher up in the recovery engine."""

    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_s = timeout_s
        self._transport = transport  # for tests

    def _client(self) -> httpx.AsyncClient:
        headers = {"content-type": "application/json"}
        if self.api_key:
            headers["authorization"] = f"Bearer {self.api_key}"
        return httpx.AsyncClient(
            base_url=self.base_url,
            headers=headers,
            timeout=self.timeout_s,
            transport=self._transport,
        )

    async def complete(
        self,
        messages: list[Message],
        *,
        json: bool = False,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> CompletionResult:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [m.model_dump() for m in messages],
            "temperature": temperature,
        }
        if json:
            payload["response_format"] = {"type": "json_object"}
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        t0 = time.monotonic()
        async with self._client() as client:
            try:
                r = await client.post("/chat/completions", json=payload)
            except httpx.HTTPError as e:
                raise ProviderError(self.name, None, f"transport: {e}") from e
        latency_ms = int((time.monotonic() - t0) * 1000)

        if r.status_code >= 400:
            raise ProviderError(self.name, r.status_code, r.text)

        data = r.json()
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        usage = data.get("usage") or {}
        return CompletionResult(
            content=(msg.get("content") or "").strip(),
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            latency_ms=latency_ms,
            model=data.get("model", self.model),
            finish_reason=choice.get("finish_reason", ""),
            provider=self.name,
        )

    async def list_models(self) -> list[str]:
        """Best-effort: not every endpoint implements /v1/models. Used at startup
        to verify the configured model exists (Groq does; Ollama does)."""
        async with self._client() as client:
            r = await client.get("/models")
        if r.status_code >= 400:
            raise ProviderError(self.name, r.status_code, r.text)
        data = r.json()
        return [m.get("id", "") for m in data.get("data", [])]
