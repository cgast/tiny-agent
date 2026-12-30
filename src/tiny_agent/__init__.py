"""tiny-agent: a minimal, pipeable, allowlist-only CLI micro-agent."""

from .core import AgentCallbacks, AgentConfig, AgentResult, run_agent
from .llm import LLMError, LLMResponse, ToolCall, Usage, chat_completion
from .tools import ToolError, ToolSpec, load_tools, run_tool

__version__ = "0.4.0"

__all__ = [
    "__version__",
    "AgentCallbacks",
    "AgentConfig",
    "AgentResult",
    "LLMError",
    "LLMResponse",
    "ToolCall",
    "ToolError",
    "ToolSpec",
    "Usage",
    "chat_completion",
    "load_tools",
    "run_agent",
    "run_tool",
]
