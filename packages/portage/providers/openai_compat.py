"""One client that speaks the OpenAI-compatible chat/completions dialect.

Serves Groq (default), Ollama's /v1 shim, and OpenAI itself. The only thing
that varies is base_url + api_key + model. Which of those live where is in
portage.config.Settings.

Retry policy — two orthogonal layers, deliberately kept apart:
  * This client retries TRANSPORT failures: HTTP 429 (rate limit) and 5xx,
    with backoff that honors a server's retry-after. These are infrastructure
    hiccups, not agent behavior, and every caller (runtime, planner, verifier)
    wants them handled the same way in every mode.
  * The recovery engine retries AGENT ACTION failures (a click that resolved
    to nothing, a stalled nav). That is strategy, and it lives there.

The first real-provider run died on an unretried 429 whose own body said
"try again in 3.9s" — the harness called it a fatal task failure. This layer
closes that gap.
"""
from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from portage.providers.base import CompletionResult, Message

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
_RETRY_AFTER_IN_BODY = re.compile(r"try again in ([0-9]+(?:\.[0-9]+)?)\s*s", re.IGNORECASE)


class ProviderError(RuntimeError):
    def __init__(
        self, provider: str, status: int | None, body: str, *, retry_after: float | None = None
    ) -> None:
        super().__init__(f"{provider} failed (status={status}): {body[:300]}")
        self.provider = provider
        self.status = status
        self.body = body
        self.retry_after = retry_after

    @property
    def retryable(self) -> bool:
        return self.status in RETRYABLE_STATUS or self.status is None  # None == transport


def _to_wire(m: Message) -> dict[str, Any]:
    """OpenAI-compatible message dict. Text-only messages keep a string
    `content`; a message with images becomes the multimodal content-array form.
    The `images` field itself is never sent."""
    if not m.images:
        return {"role": m.role, "content": m.content}
    parts: list[dict[str, Any]] = [{"type": "text", "text": m.content}]
    for url in m.images:
        parts.append({"type": "image_url", "image_url": {"url": url}})
    return {"role": m.role, "content": parts}


def _parse_retry_after(r: httpx.Response) -> float | None:
    """Server-suggested wait, in seconds. Header first, then the message body
    (Groq puts 'try again in 3.9s' there even when the header is absent)."""
    hdr = r.headers.get("retry-after")
    if hdr:
        try:
            return float(hdr)
        except ValueError:
            pass
    m = _RETRY_AFTER_IN_BODY.search(r.text)
    return float(m.group(1)) if m else None


class OpenAICompatibleProvider:
    """Client with bounded transport-level retries (rate-limit / 5xx)."""

    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
        max_retries: int = 4,
        retry_cap_s: float = 30.0,
        retry_total_cap_s: float = 120.0,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_s = timeout_s
        self._transport = transport  # for tests
        self.max_retries = max_retries
        self.retry_cap_s = retry_cap_s          # ceiling on any single wait
        self.retry_total_cap_s = retry_total_cap_s  # ceiling on cumulative wait
        self._sleep = sleep or asyncio.sleep    # injectable so tests don't stall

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

    def _backoff(self, attempt: int) -> float:
        return min(0.5 * (2 ** attempt), self.retry_cap_s)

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
            "messages": [_to_wire(m) for m in messages],
            "temperature": temperature,
        }
        if json:
            payload["response_format"] = {"type": "json_object"}
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        attempt = 0
        slept_total = 0.0
        while True:
            t0 = time.monotonic()
            async with self._client() as client:
                try:
                    r = await client.post("/chat/completions", json=payload)
                    transport_err: ProviderError | None = None
                except httpx.HTTPError as e:
                    r = None
                    # Include the exception TYPE: many httpx errors (e.g.
                    # ReadTimeout, RemoteProtocolError) stringify to "", which
                    # otherwise leaves "transport: " with no clue what happened.
                    transport_err = ProviderError(
                        self.name, None, f"transport: {type(e).__name__}: {e}")

            if transport_err is not None:
                if await self._maybe_wait(attempt, None, slept_total) is False:
                    raise transport_err
                slept_total += self._last_wait
                attempt += 1
                continue

            assert r is not None
            if r.status_code >= 400:
                err = ProviderError(
                    self.name, r.status_code, r.text, retry_after=_parse_retry_after(r)
                )
                if err.retryable and (
                    await self._maybe_wait(attempt, err.retry_after, slept_total) is not False
                ):
                    slept_total += self._last_wait
                    attempt += 1
                    continue
                raise err

            latency_ms = int((time.monotonic() - t0) * 1000)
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

    async def _maybe_wait(
        self, attempt: int, retry_after: float | None, slept_total: float
    ) -> bool:
        """Sleep before the next attempt, or return False if we must give up
        (retries exhausted, or the total-wait budget would be blown)."""
        if attempt >= self.max_retries:
            self._last_wait = 0.0
            return False
        wait = retry_after if retry_after is not None else self._backoff(attempt)
        wait = min(wait, self.retry_cap_s)
        if slept_total + wait > self.retry_total_cap_s:
            self._last_wait = 0.0
            return False
        self._last_wait = wait
        await self._sleep(wait)
        return True

    async def list_models(self) -> list[str]:
        """Best-effort: not every endpoint implements /v1/models. Used at startup
        to verify the configured model exists (Groq does; Ollama does)."""
        async with self._client() as client:
            r = await client.get("/models")
        if r.status_code >= 400:
            raise ProviderError(self.name, r.status_code, r.text)
        data = r.json()
        return [m.get("id", "") for m in data.get("data", [])]
