"""Unix-first CLI for tiny-agent (results -> stdout, progress -> stderr)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .core import DEFAULT_MODELS, AgentCallbacks, AgentConfig, run_agent
from .llm import LLMError
from .tools import ToolError, ToolSpec, load_tools


def _use_color() -> bool:
    if os.getenv("NO_COLOR"):
        return False
    if os.getenv("FORCE_COLOR"):
        return True
    return hasattr(sys.stderr, "isatty") and sys.stderr.isatty()


def _resolve_tool_paths(explicit: list[str] | None, workspace: Path) -> list[Path]:
    if explicit:
        pkg_root = Path(__file__).resolve().parents[2]
        resolved: list[Path] = []
        for raw in explicit:
            candidate = Path(raw)
            if candidate.is_file():
                resolved.append(candidate)
            elif (pkg_root / raw).is_file():
                resolved.append(pkg_root / raw)
            else:
                resolved.append(candidate)
        return resolved
    candidates = [
        workspace / "commands.json",
        Path.cwd() / "commands.json",
        Path.home() / ".config" / "tiny-agent" / "commands.json",
        Path.home() / ".agent" / "commands.json",
    ]
    for path in candidates:
        if path.is_file():
            return [path]
    return []


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tiny-agent",
        description="Minimal, pipeable, allowlist-only CLI micro-agent.",
    )
    p.add_argument("goal", nargs="*", help="Task prompt (optional if piped via stdin)")
    p.add_argument(
        "-t",
        "--tools",
        action="append",
        metavar="FILE",
        help="Allowlist JSON tool file (repeatable; later files override earlier)",
    )
    p.add_argument("--no-tools", action="store_true", help="Run with no tools (pure stdin/prompt LLM)")
    p.add_argument("--list-tools", action="store_true", help="Print loaded tools and exit")
    p.add_argument("-w", "--workspace", default=".", help="Workspace directory and path jail root")
    p.add_argument("-p", "--provider", choices=["openai", "anthropic"], help="LLM provider")
    p.add_argument("-m", "--model", help="LLM model name")
    p.add_argument("--base-url", help="Override API base URL (e.g. Ollama, OpenRouter, vLLM)")
    p.add_argument("--max-steps", type=int, help="Maximum agent loop steps (default: 20)")
    p.add_argument("--timeout", type=int, help="Per-command timeout in seconds (default: 30)")
    p.add_argument("--json", action="store_true", dest="json_output", help="Emit JSON result to stdout")
    p.add_argument("-q", "--quiet", action="store_true", help="Suppress progress output on stderr")
    p.add_argument("-v", "--verbose", action="store_true", help="Show model text and tool outputs on stderr")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def _print_tools(tools: list[ToolSpec]) -> None:
    if not tools:
        print("No tools loaded.", file=sys.stderr)
        return
    for t in tools:
        params = ", ".join((t.parameters.get("properties") or {}).keys()) or "none"
        print(f"{t.name} ({params}): {t.description}")


def main(argv: list[str] | None = None, *, stdin: Any = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    workspace = Path(args.workspace).resolve()
    if not workspace.is_dir():
        print(f"error: workspace directory not found: {workspace}", file=sys.stderr)
        return 1

    try:
        if args.no_tools:
            tools: list[ToolSpec] = []
        else:
            tool_paths = _resolve_tool_paths(args.tools, workspace)
            tools = load_tools(tool_paths) if tool_paths else []
    except ToolError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.list_tools:
        _print_tools(tools)
        return 0

    stdin_stream = sys.stdin if stdin is None else stdin
    piped = ""
    if not stdin_stream.isatty():
        piped = stdin_stream.read().strip()

    goal_text = " ".join(args.goal).strip()
    stdin_context: str | None = None
    if goal_text and piped:
        stdin_context = piped
    elif not goal_text and piped:
        goal_text = piped
    elif not goal_text:
        parser.print_help(sys.stderr)
        return 1

    cfg = AgentConfig.from_env()
    cfg.workspace = workspace
    if args.provider:
        cfg.provider = args.provider
        if not args.model and not os.getenv("LLM_MODEL"):
            cfg.model = DEFAULT_MODELS.get(args.provider, cfg.model)
    if args.model:
        cfg.model = args.model
    if args.base_url:
        cfg.base_url = args.base_url
    if args.max_steps is not None:
        cfg.max_steps = args.max_steps
    if args.timeout is not None:
        cfg.command_timeout = args.timeout

    color = _use_color()
    dim = "\033[2m" if color else ""
    yellow = "\033[33m" if color else ""
    reset = "\033[0m" if color else ""

    def log(msg: str) -> None:
        if not args.quiet:
            print(msg, file=sys.stderr)

    callbacks = AgentCallbacks(
        on_step=(lambda s, m: log(f"{dim}[step {s}/{m}]{reset}")) if args.verbose else None,
        on_text=(lambda txt: log(f"{dim}{txt}{reset}")) if args.verbose else None,
        on_tool_call=lambda name, a: log(f"{yellow}> {name}{reset} {dim}{json.dumps(a)}{reset}"),
        on_tool_result=(
            lambda name, res: log(f"{dim}  <- {res.splitlines()[0][:140] if res else ''}{reset}")
        )
        if args.verbose
        else None,
    )

    try:
        result = run_agent(
            goal_text,
            tools,
            cfg,
            stdin_context=stdin_context,
            callbacks=callbacks,
        )
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    except (LLMError, ToolError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.json_output:
        payload = {
            "output": result.output,
            "completed": result.completed,
            "steps": result.steps,
            "usage": {
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
            },
            "tool_calls": result.tool_calls,
        }
        print(json.dumps(payload, indent=2))
    else:
        print(result.output)

    if not args.quiet and not args.json_output:
        log(
            f"{dim}[done in {result.steps} step(s) | "
            f"{result.input_tokens} in / {result.output_tokens} out tokens]{reset}"
        )

    return 0 if result.completed else 2


if __name__ == "__main__":
    sys.exit(main())
