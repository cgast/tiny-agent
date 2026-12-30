"""Zero-dependency HTTP client for OpenAI-compatible and Anthropic chat APIs."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com"
ANTHROPIC_API_VERSION = "2023-06-01"
RETRYABLE_STATUSES = {429, 500, 502, 503, 504}


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    raw_error: str | None = None


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)


class LLMError(RuntimeError):
    """Error returned by an LLM provider."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def _post_json(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    *,
    timeout: int,
    max_retries: int,
) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    last_err: Exception | None = None

    for attempt in range(max_retries + 1):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            detail = _extract_error_message(err_body) or exc.reason
            if exc.code in RETRYABLE_STATUSES and attempt < max_retries:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                delay = _retry_delay(attempt, retry_after)
                time.sleep(delay)
                last_err = LLMError(f"HTTP {exc.code}: {detail}", status_code=exc.code)
                continue
            raise LLMError(f"HTTP {exc.code}: {detail}", status_code=exc.code) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = LLMError(f"Network error: {exc}")
            if attempt < max_retries:
                time.sleep(_retry_delay(attempt))
                continue
            raise last_err from exc

    raise last_err or LLMError("LLM request failed")


def _retry_delay(attempt: int, retry_after: str | None = None) -> float:
    if retry_after:
        try:
            return min(max(float(retry_after), 0.1), 30.0)
        except ValueError:
            pass
    return float(min(2**attempt, 16))


def _extract_error_message(raw: str) -> str:
    try:
        data = json.loads(raw)
        err = data.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err)
        if err:
            return str(err)
    except (ValueError, AttributeError):
        pass
    return raw.strip()[:300]


def _call_openai(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    model: str,
    api_key: str | None,
    base_url: str | None,
    timeout: int,
    max_retries: int,
    max_tokens: int,
) -> LLMResponse:
    resolved_base = (base_url or DEFAULT_OPENAI_BASE_URL).rstrip("/")
    resolved_key = api_key or os.getenv("OPENAI_API_KEY") or os.getenv("LLM_API_KEY")
    if resolved_base == DEFAULT_OPENAI_BASE_URL and not resolved_key:
        raise LLMError("OPENAI_API_KEY environment variable is not set")

    oai_messages: list[dict[str, Any]] = []
    for msg in messages:
        role = msg["role"]
        if role == "assistant":
            entry: dict[str, Any] = {"role": "assistant", "content": msg.get("content") or None}
            tcs: list[ToolCall] = msg.get("tool_calls") or []
            if tcs:
                entry["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
                    }
                    for tc in tcs
                ]
            oai_messages.append(entry)
        elif role == "tool":
            oai_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": msg["tool_call_id"],
                    "content": msg["content"],
                }
            )
        else:
            oai_messages.append({"role": role, "content": msg["content"]})

    payload: dict[str, Any] = {
        "model": model,
        "messages": oai_messages,
        "max_tokens": max_tokens,
    }
    if tools:
        payload["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["parameters"],
                },
            }
            for t in tools
        ]
        payload["tool_choice"] = "auto"

    headers = {"Content-Type": "application/json"}
    if resolved_key:
        headers["Authorization"] = f"Bearer {resolved_key}"

    data = _post_json(
        f"{resolved_base}/chat/completions",
        headers,
        payload,
        timeout=timeout,
        max_retries=max_retries,
    )

    choices = data.get("choices") or []
    if not choices:
        raise LLMError("Provider returned no choices")
    msg_out = choices[0].get("message") or {}

    parsed_calls: list[ToolCall] = []
    for raw_tc in msg_out.get("tool_calls") or []:
        fn = raw_tc.get("function") or {}
        raw_args = fn.get("arguments", "{}")
        if isinstance(raw_args, dict):
            parsed_calls.append(ToolCall(id=raw_tc["id"], name=fn["name"], arguments=raw_args))
        else:
            try:
                args_dict = json.loads(raw_args) if raw_args else {}
                if not isinstance(args_dict, dict):
                    raise ValueError("tool arguments must be a JSON object")
                parsed_calls.append(ToolCall(id=raw_tc["id"], name=fn["name"], arguments=args_dict))
            except (ValueError, TypeError) as exc:
                parsed_calls.append(
                    ToolCall(
                        id=raw_tc["id"],
                        name=fn.get("name", ""),
                        arguments={},
                        raw_error=f"Invalid JSON arguments: {exc}",
                    )
                )

    raw_usage = data.get("usage") or {}
    return LLMResponse(
        text=msg_out.get("content") or "",
        tool_calls=parsed_calls,
        usage=Usage(
            input_tokens=int(raw_usage.get("prompt_tokens", 0)),
            output_tokens=int(raw_usage.get("completion_tokens", 0)),
        ),
    )


def _call_anthropic(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    model: str,
    api_key: str | None,
    base_url: str | None,
    timeout: int,
    max_retries: int,
    max_tokens: int,
) -> LLMResponse:
    resolved_key = api_key or os.getenv("ANTHROPIC_API_KEY") or os.getenv("LLM_API_KEY")
    if not resolved_key:
        raise LLMError("ANTHROPIC_API_KEY environment variable is not set")

    resolved_base = (base_url or DEFAULT_ANTHROPIC_BASE_URL).rstrip("/")
    endpoint = f"{resolved_base}/messages" if resolved_base.endswith("/v1") else f"{resolved_base}/v1/messages"

    system_parts: list[str] = []
    ant_messages: list[dict[str, Any]] = []

    for msg in messages:
        role = msg["role"]
        if role == "system":
            system_parts.append(msg["content"])
        elif role == "assistant":
            blocks: list[dict[str, Any]] = []
            if msg.get("content"):
                blocks.append({"type": "text", "text": msg["content"]})
            for tc in msg.get("tool_calls") or []:
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": tc.id,
                        "name": tc.name,
                        "input": tc.arguments,
                    }
                )
            ant_messages.append({"role": "assistant", "content": blocks or [{"type": "text", "text": ""}]})
        elif role == "tool":
            result_block = {
                "type": "tool_result",
                "tool_use_id": msg["tool_call_id"],
                "content": msg["content"],
            }
            if (
                ant_messages
                and ant_messages[-1]["role"] == "user"
                and isinstance(ant_messages[-1]["content"], list)
                and ant_messages[-1]["content"]
                and ant_messages[-1]["content"][0].get("type") == "tool_result"
            ):
                ant_messages[-1]["content"].append(result_block)
            else:
                ant_messages.append({"role": "user", "content": [result_block]})
        else:
            ant_messages.append({"role": "user", "content": msg["content"]})

    payload: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": ant_messages,
    }
    if system_parts:
        payload["system"] = "\n\n".join(system_parts)
    if tools:
        payload["tools"] = [
            {
                "name": t["name"],
                "description": t["description"],
                "input_schema": t["parameters"],
            }
            for t in tools
        ]

    headers = {
        "Content-Type": "application/json",
        "x-api-key": resolved_key,
        "anthropic-version": ANTHROPIC_API_VERSION,
    }

    data = _post_json(endpoint, headers, payload, timeout=timeout, max_retries=max_retries)

    text_parts: list[str] = []
    parsed_calls: list[ToolCall] = []
    for block in data.get("content") or []:
        btype = block.get("type")
        if btype == "text":
            text_parts.append(block.get("text", ""))
        elif btype == "tool_use":
            args = block.get("input") or {}
            parsed_calls.append(
                ToolCall(
                    id=block["id"],
                    name=block["name"],
                    arguments=args if isinstance(args, dict) else {},
                )
            )

    raw_usage = data.get("usage") or {}
    return LLMResponse(
        text="".join(text_parts),
        tool_calls=parsed_calls,
        usage=Usage(
            input_tokens=int(raw_usage.get("input_tokens", 0)),
            output_tokens=int(raw_usage.get("output_tokens", 0)),
        ),
    )


def chat_completion(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    provider: str = "openai",
    model: str = "gpt-4o-mini",
    api_key: str | None = None,
    base_url: str | None = None,
    timeout: int = 60,
    max_retries: int = 3,
    max_tokens: int = 4096,
) -> LLMResponse:
    """Send a chat completion request to OpenAI-compatible or Anthropic endpoints."""
    if provider == "openai":
        return _call_openai(
            messages,
            tools,
            model=model,
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            max_tokens=max_tokens,
        )
    if provider == "anthropic":
        return _call_anthropic(
            messages,
            tools,
            model=model,
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            max_tokens=max_tokens,
        )
    raise LLMError(f"Unsupported LLM provider: {provider!r} (expected 'openai' or 'anthropic')")
