"""Minimal callback-driven agent loop with zero I/O dependencies."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .llm import LLMResponse, chat_completion
from .tools import ToolSpec, run_tool

DEFAULT_SYSTEM_PROMPT = """You are a focused command-line agent operating inside a workspace with a strict allowlist of tools.

Rules:
- Use only the provided tools when you need to inspect files or run commands.
- Analyze tool outputs and piped stdin directly; do not ask follow-up questions.
- Keep your final answer concise, accurate, and ready to be piped to stdout."""

DEFAULT_MODELS = {
    "openai": "gpt-4o-mini",
    "anthropic": "claude-sonnet-4-20250514",
}


@dataclass
class AgentConfig:
    provider: str = "openai"
    model: str = "gpt-4o-mini"
    api_key: str | None = None
    base_url: str | None = None
    workspace: Path = field(default_factory=lambda: Path("."))
    max_steps: int = 20
    command_timeout: int = 30
    llm_timeout: int = 60
    max_retries: int = 3
    max_output_chars: int = 8000
    max_tokens: int = 4096
    system_prompt: str = DEFAULT_SYSTEM_PROMPT

    @classmethod
    def from_env(cls) -> AgentConfig:
        provider = os.getenv("LLM_PROVIDER", "openai").strip().lower()
        default_model = DEFAULT_MODELS.get(provider, "gpt-4o-mini")
        return cls(
            provider=provider,
            model=os.getenv("LLM_MODEL", default_model),
            api_key=os.getenv("LLM_API_KEY") or None,
            base_url=os.getenv("LLM_BASE_URL") or None,
            max_steps=int(os.getenv("MAX_STEPS", os.getenv("MAX_ITERATIONS", "20"))),
            command_timeout=int(os.getenv("COMMAND_TIMEOUT", "30")),
            llm_timeout=int(os.getenv("LLM_TIMEOUT", "60")),
            max_retries=int(os.getenv("MAX_RETRIES", "3")),
            max_output_chars=int(os.getenv("MAX_OUTPUT_SIZE", "8000")),
            max_tokens=int(os.getenv("MAX_TOKENS", "4096")),
        )


@dataclass
class AgentCallbacks:
    on_step: Callable[[int, int], None] | None = None
    on_text: Callable[[str], None] | None = None
    on_tool_call: Callable[[str, dict[str, Any]], None] | None = None
    on_tool_result: Callable[[str, str], None] | None = None


@dataclass
class AgentResult:
    output: str
    completed: bool
    steps: int
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: list[dict[str, Any]] = field(default_factory=list)


LLMCallable = Callable[..., LLMResponse]


def run_agent(
    goal: str,
    tools: list[ToolSpec],
    config: AgentConfig | None = None,
    *,
    stdin_context: str | None = None,
    callbacks: AgentCallbacks | None = None,
    llm_fn: LLMCallable = chat_completion,
) -> AgentResult:
    """Execute the autonomous tool-calling loop and return an AgentResult."""
    cfg = config or AgentConfig.from_env()
    cb = callbacks or AgentCallbacks()
    tool_map = {t.name: t for t in tools}
    tool_schemas = [t.to_schema() for t in tools]

    user_content = goal
    if stdin_context:
        user_content = f"<stdin>\n{stdin_context}\n</stdin>\n\n{goal}"

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": cfg.system_prompt},
        {"role": "user", "content": user_content},
    ]

    total_in = 0
    total_out = 0
    trace: list[dict[str, Any]] = []
    last_text = ""

    for step in range(1, cfg.max_steps + 1):
        if cb.on_step:
            cb.on_step(step, cfg.max_steps)

        response = llm_fn(
            messages,
            tool_schemas,
            provider=cfg.provider,
            model=cfg.model,
            api_key=cfg.api_key,
            base_url=cfg.base_url,
            timeout=cfg.llm_timeout,
            max_retries=cfg.max_retries,
            max_tokens=cfg.max_tokens,
        )

        total_in += response.usage.input_tokens
        total_out += response.usage.output_tokens

        messages.append(
            {
                "role": "assistant",
                "content": response.text,
                "tool_calls": response.tool_calls,
            }
        )

        if response.text:
            last_text = response.text.strip()
            if cb.on_text:
                cb.on_text(last_text)

        if not response.tool_calls:
            return AgentResult(
                output=last_text,
                completed=True,
                steps=step,
                input_tokens=total_in,
                output_tokens=total_out,
                tool_calls=trace,
            )

        for tc in response.tool_calls:
            if cb.on_tool_call:
                cb.on_tool_call(tc.name, tc.arguments)

            if tc.raw_error:
                result = f"Error: {tc.raw_error}"
            elif tc.name not in tool_map:
                result = f"Error: unknown tool {tc.name!r}"
            else:
                result = run_tool(
                    tool_map[tc.name],
                    tc.arguments,
                    workspace=cfg.workspace,
                    timeout=cfg.command_timeout,
                    max_output=cfg.max_output_chars,
                )

            if cb.on_tool_result:
                cb.on_tool_result(tc.name, result)

            trace.append(
                {
                    "name": tc.name,
                    "arguments": tc.arguments,
                    "output": result[:500],
                }
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "name": tc.name,
                    "content": result,
                }
            )

    return AgentResult(
        output=last_text or f"Max steps ({cfg.max_steps}) reached without completion.",
        completed=False,
        steps=cfg.max_steps,
        input_tokens=total_in,
        output_tokens=total_out,
        tool_calls=trace,
    )
