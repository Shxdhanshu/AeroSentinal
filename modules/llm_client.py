"""Single entry point for every LLM call.

Uses the OpenAI-compatible chat-completions format, which Gemini, Groq and OpenAI all serve,
so changing provider is a config change. Standard library only (urllib) - no SDK dependency.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

import config
from modules.logger import get_logger

log = get_logger(__name__)

# Defaults can go stale as providers rename models: override with LLM_MODEL / LLM_BASE_URL in .env.
PROVIDERS: dict[str, tuple[str, str]] = {
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "gemini-2.5-flash"),
    "groq": ("https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"),
    "openai": ("https://api.openai.com/v1", "gpt-4o-mini"),
}
RETRY_STATUS = {429, 500, 502, 503, 504}


class LLMError(RuntimeError):
    """Raised when the LLM is unavailable or fails; callers fall back to rule-based logic."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ChatReply:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    raw_message: dict[str, Any] = field(default_factory=dict)


class LLMClient:
    def __init__(self, provider: str | None = None, model: str | None = None, api_key: str | None = None,
                 base_url: str | None = None, timeout_s: float | None = None, max_retries: int = 2) -> None:
        # read config at call time (not import time) so settings and tests can change it
        provider = config.LLM_PROVIDER if provider is None else provider
        model = config.LLM_MODEL if model is None else model
        api_key = config.LLM_API_KEY if api_key is None else api_key
        base_url = config.LLM_BASE_URL if base_url is None else base_url
        timeout_s = config.LLM_TIMEOUT_S if timeout_s is None else timeout_s
        self.provider = provider.lower()
        default_url, default_model = PROVIDERS.get(self.provider, ("", ""))
        self.base_url = (base_url or default_url).rstrip("/")
        self.model = model or default_model
        self.api_key = api_key
        self.timeout_s = timeout_s
        self.max_retries = max_retries

    @property
    def available(self) -> bool:
        return bool(self.api_key and self.base_url and self.model)

    def why_unavailable(self) -> str | None:
        if not self.api_key:
            return "LLM_API_KEY is not set (see .env.example)"
        if not self.base_url:
            return f"Unknown LLM_PROVIDER {self.provider!r}; set LLM_BASE_URL"
        if not self.model:
            return "LLM_MODEL is not set"
        return None

    # --- requests -----------------------------------------------------------------------

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        reason = self.why_unavailable()
        if reason:
            raise LLMError(reason)
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions", data=body, method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"})
        last_error = "unknown error"
        for attempt in range(self.max_retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:300] if exc.fp else ""
                last_error = f"HTTP {exc.code}: {detail}"
                if exc.code not in RETRY_STATUS:
                    break
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = f"network error: {exc}"
            except json.JSONDecodeError as exc:
                last_error = f"invalid JSON from provider: {exc}"
                break
            if attempt < self.max_retries:
                time.sleep(0.5 * (2 ** attempt))
        log.warning("LLM request failed (%s): %s", self.provider, last_error)
        raise LLMError(last_error)

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
             temperature: float = 0.1) -> ChatReply:
        payload: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": temperature}
        if tools:
            payload["tools"] = tools
        data = self._post(payload)
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Unexpected response shape: {str(data)[:200]}") from exc
        calls = []
        for call in message.get("tool_calls") or []:
            fn = call.get("function", {})
            try:
                args = json.loads(fn.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"_invalid_json": fn.get("arguments")}
            calls.append(ToolCall(call.get("id", fn.get("name", "call")), fn.get("name", ""), args))
        return ChatReply(message.get("content") or "", calls, message)

    def complete(self, prompt: str, system: str | None = None) -> str:
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        return self.chat(messages).content.strip()
