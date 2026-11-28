"""DeepSeek chat client with bounded retries and usage accounting."""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Any, Awaitable, Callable

import httpx

from .config import Config, estimate_cost, estimate_tokens
from .db import Database

log = logging.getLogger(__name__)


class DeepSeekError(RuntimeError):
    pass


class DeepSeekClient:
    def __init__(self, config: Config, db: Database,
                 transport: httpx.AsyncBaseTransport | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        self.config = config
        self.db = db
        self._sleep = sleep
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(config.request_timeout, connect=15.0),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def chat(self, messages: list[dict[str, str]], *, max_tokens: int,
                   temperature: float = 0.7, request_type: str = "chat",
                   conversation_id: int | None = None,
                   est_input_tokens: int | None = None) -> str:
        if not self.config.deepseek_configured:
            raise DeepSeekError("DEEPSEEK_API_KEY is not configured.")

        payload = {
            "model": self.config.deepseek_model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": False,
        }
        if self.config.deepseek_reasoning_effort:
            payload["reasoning_effort"] = self.config.deepseek_reasoning_effort
        headers = {
            "Authorization": f"Bearer {self.config.deepseek_api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self.config.deepseek_base_url}/chat/completions"
        attempts = self.config.max_retries + 1
        last_error = "request failed"

        for attempt in range(attempts):
            retry_after = 0.0
            try:
                response = await self._client.post(url, json=payload, headers=headers)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = f"network: {type(exc).__name__}"
                if attempt + 1 < attempts:
                    await self._sleep(min(8.0, 1.2 * (2 ** attempt)) + random.random() * 0.3)
                    continue
                self._record_error(request_type, conversation_id, est_input_tokens, last_error)
                raise DeepSeekError(f"DeepSeek network error: {last_error}") from exc

            if response.status_code == 429 or response.status_code >= 500:
                last_error = f"HTTP {response.status_code}"
                if response.status_code == 429:
                    try:
                        retry_after = min(10.0, float(response.headers.get("retry-after", "0")))
                    except ValueError:
                        retry_after = 0.0
                if attempt + 1 < attempts:
                    delay = retry_after or (1.2 * (2 ** attempt) + random.random() * 0.3)
                    log.warning("DeepSeek %s; retrying in %.1fs (%d/%d)",
                                last_error, delay, attempt + 1, attempts - 1)
                    await self._sleep(delay)
                    continue
                self._record_error(request_type, conversation_id, est_input_tokens, last_error)
                raise DeepSeekError(f"DeepSeek unavailable ({last_error}).")

            if response.status_code != 200:
                detail = ""
                try:
                    body = response.json()
                    detail = str(body.get("error", {}).get("message", ""))[:300]
                except Exception:
                    detail = response.text[:300]
                last_error = f"HTTP {response.status_code}: {detail}".strip()
                self._record_error(request_type, conversation_id, est_input_tokens, last_error)
                raise DeepSeekError(last_error)

            try:
                data = response.json()
                content = data["choices"][0]["message"]["content"]
            except Exception as exc:
                self._record_error(request_type, conversation_id, est_input_tokens,
                                   "invalid response payload")
                raise DeepSeekError("DeepSeek returned an invalid response.") from exc
            if not isinstance(content, str) or not content.strip():
                self._record_error(request_type, conversation_id, est_input_tokens,
                                   "empty response")
                raise DeepSeekError("DeepSeek returned an empty response.")

            self._record_success(
                request_type, conversation_id, est_input_tokens, content,
                data.get("usage") or {},
            )
            return content.strip()

        raise DeepSeekError(f"DeepSeek request failed: {last_error}")

    def _record_success(self, request_type: str, conversation_id: int | None,
                        est_input_tokens: int | None, content: str,
                        usage: dict[str, Any]) -> None:
        prompt = usage.get("prompt_tokens")
        completion = usage.get("completion_tokens")
        cached = usage.get("prompt_cache_hit_tokens")
        cache_miss = usage.get("prompt_cache_miss_tokens")
        reasoning = usage.get("reasoning_tokens")
        details = usage.get("completion_tokens_details") or {}
        if reasoning is None and isinstance(details, dict):
            reasoning = details.get("reasoning_tokens")
        total = usage.get("total_tokens")
        cost = estimate_cost(self.config, prompt, completion, cached, cache_miss)
        try:
            self.db.usage_add(
                model=self.config.deepseek_model,
                request_type=request_type,
                conversation_id=conversation_id,
                input_tokens=prompt,
                output_tokens=completion,
                cached_tokens=cached,
                cache_miss_tokens=cache_miss,
                reasoning_tokens=reasoning,
                total_tokens=total,
                est_input_tokens=est_input_tokens,
                est_output_tokens=estimate_tokens(content),
                cost_estimate=cost,
                error=None,
            )
        except Exception:
            log.exception("Could not record API usage (response was still delivered).")
        log.info(
            "deepseek %s in=%s out=%s cached=%s total=%s",
            request_type, prompt, completion, cached, total,
        )

    def _record_error(self, request_type: str, conversation_id: int | None,
                      est_input_tokens: int | None, error: str) -> None:
        try:
            self.db.usage_add(
                model=self.config.deepseek_model,
                request_type=request_type,
                conversation_id=conversation_id,
                input_tokens=None, output_tokens=None, cached_tokens=None,
                cache_miss_tokens=None, reasoning_tokens=None, total_tokens=None,
                est_input_tokens=est_input_tokens, est_output_tokens=None,
                cost_estimate=None, error=error[:500],
            )
        except Exception:
            log.exception("Could not record API error usage.")
