"""Allowlist-only CLI tool loader, validator, and safe subprocess executor."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")
SENSITIVE_ENV_TOKENS = (
    "API_KEY",
    "SECRET",
    "TOKEN",
    "PASSWORD",
    "CREDENTIAL",
    "PRIVATE_KEY",
)
SENSITIVE_ENV_PREFIXES = ("OPENAI_", "ANTHROPIC_", "LLM_", "AWS_", "GH_", "GITHUB_")


class ToolError(ValueError):
    """Raised when a tool definition or invocation is invalid."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    argv: tuple[str, ...]
    parameters: dict[str, Any]
    path_params: tuple[str, ...] = ()

    def to_schema(self) -> dict[str, Any]:
        """Return provider-neutral tool schema (strips custom path format metadata)."""
        props = {}
        for k, v in (self.parameters.get("properties") or {}).items():
            clean = dict(v)
            if clean.get("format") == "path":
                clean.pop("format")
            props[k] = clean
        schema: dict[str, Any] = {"type": "object", "properties": props}
        if self.parameters.get("required"):
            schema["required"] = list(self.parameters["required"])
        return {"name": self.name, "description": self.description, "parameters": schema}


def parse_tool_spec(raw: dict[str, Any], source: str = "<inline>") -> ToolSpec:
    """Validate and construct a ToolSpec from a JSON dict."""
    if not isinstance(raw, dict):
        raise ToolError(f"{source}: tool entry must be a JSON object")

    name = raw.get("name", "")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ToolError(f"{source}: invalid tool name {name!r}")

    if "command" in raw and "argv" not in raw:
        raise ToolError(
            f"{source}: tool {name!r} uses legacy 'command' string; use explicit 'argv' list"
        )

    argv = raw.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(p, str) and p for p in argv):
        raise ToolError(f"{source}: tool {name!r} must define a non-empty 'argv' list of strings")

    description = raw.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ToolError(f"{source}: tool {name!r} must define a non-empty 'description'")

    params = raw.get("parameters") or {"type": "object", "properties": {}}
    if not isinstance(params, dict) or params.get("type", "object") != "object":
        raise ToolError(f"{source}: tool {name!r} parameters must be a JSON Schema object")

    props = params.get("properties") or {}
    if not isinstance(props, dict):
        raise ToolError(f"{source}: tool {name!r} parameters.properties must be an object")

    for token in argv:
        for ph in PLACEHOLDER_RE.findall(token):
            if ph not in props:
                raise ToolError(
                    f"{source}: tool {name!r} references undefined placeholder '{{{ph}}}'"
                )

    path_params = set(raw.get("path_params") or [])
    for prop_name, prop_def in props.items():
        if isinstance(prop_def, dict) and prop_def.get("format") == "path":
            path_params.add(prop_name)

    unknown_path_params = path_params - set(props.keys())
    if unknown_path_params:
        raise ToolError(
            f"{source}: tool {name!r} path_params references unknown properties: {sorted(unknown_path_params)}"
        )

    return ToolSpec(
        name=name,
        description=description.strip(),
        argv=tuple(argv),
        parameters=params,
        path_params=tuple(sorted(path_params)),
    )


def load_tools(paths: list[Path]) -> list[ToolSpec]:
    """Load and merge one or more allowlist JSON files (later files override by name)."""
    merged: dict[str, ToolSpec] = {}
    for path in paths:
        try:
            raw_list = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ToolError(f"Failed to load tools from {path}: {exc}") from exc

        if not isinstance(raw_list, list):
            raise ToolError(f"{path}: root must be a JSON array of tool definitions")

        for item in raw_list:
            spec = parse_tool_spec(item, source=str(path))
            merged[spec.name] = spec

    return list(merged.values())


def _validate_value(name: str, value: Any, schema: dict[str, Any]) -> None:
    expected = schema.get("type")
    if expected == "string":
        if not isinstance(value, str):
            raise ToolError(f"Parameter {name!r} must be a string")
        if "\x00" in value:
            raise ToolError(f"Parameter {name!r} contains invalid NUL byte")
        pattern = schema.get("pattern")
        if pattern is not None and not re.search(pattern, value):
            raise ToolError(f"Parameter {name!r} does not match pattern {pattern!r}")
    elif expected == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ToolError(f"Parameter {name!r} must be an integer")
    elif expected == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ToolError(f"Parameter {name!r} must be a number")
    elif expected == "boolean":
        if not isinstance(value, bool):
            raise ToolError(f"Parameter {name!r} must be a boolean")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise ToolError(f"Parameter {name!r} must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ToolError(f"Parameter {name!r} must be <= {schema['maximum']}")

    if "enum" in schema and value not in schema["enum"]:
        raise ToolError(f"Parameter {name!r} must be one of {schema['enum']}")


def _check_workspace_path(param_name: str, raw_path: str, workspace: Path) -> str:
    if "\x00" in raw_path:
        raise ToolError(f"Path parameter {param_name!r} contains NUL byte")
    root = workspace.resolve()
    candidate = (root / raw_path).resolve()
    if not candidate.is_relative_to(root):
        raise ToolError(f"Path {raw_path!r} in {param_name!r} escapes workspace {root}")
    return raw_path


def build_argv(tool: ToolSpec, args: dict[str, Any], workspace: Path) -> list[str]:
    """Validate arguments against schema + workspace jail and build final argv list."""
    if not isinstance(args, dict):
        raise ToolError("Tool arguments must be a JSON object")

    props = tool.parameters.get("properties") or {}
    required = set(tool.parameters.get("required") or [])

    unknown = set(args.keys()) - set(props.keys())
    if unknown:
        raise ToolError(f"Unknown parameter(s): {', '.join(sorted(unknown))}")

    resolved_args: dict[str, Any] = {}
    for prop_name, prop_schema in props.items():
        if prop_name in args and args[prop_name] is not None:
            val = args[prop_name]
        elif "default" in prop_schema:
            val = prop_schema["default"]
        elif prop_name in required:
            raise ToolError(f"Missing required parameter: {prop_name}")
        else:
            continue

        if prop_name in required and val == "":
            raise ToolError(f"Missing required parameter: {prop_name}")

        _validate_value(prop_name, val, prop_schema)
        if prop_name in tool.path_params:
            if not isinstance(val, str):
                raise ToolError(f"Path parameter {prop_name!r} must be a string")
            _check_workspace_path(prop_name, val, workspace)
        resolved_args[prop_name] = val

    argv: list[str] = []
    for template in tool.argv:
        exact = PLACEHOLDER_RE.fullmatch(template)
        if exact:
            key = exact.group(1)
            if key not in resolved_args:
                continue
            argv.append(str(resolved_args[key]))
            continue

        placeholders = PLACEHOLDER_RE.findall(template)
        if placeholders:
            if any(k not in resolved_args for k in placeholders):
                missing = [k for k in placeholders if k not in resolved_args]
                raise ToolError(f"Missing parameter(s) for token {template!r}: {', '.join(missing)}")
            rendered = PLACEHOLDER_RE.sub(lambda m: str(resolved_args[m.group(1)]), template)
            argv.append(rendered)
        else:
            argv.append(template)

    return argv


def scrubbed_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a subprocess environment with API keys and secrets stripped."""
    src = os.environ if base_env is None else base_env
    clean: dict[str, str] = {}
    for key, val in src.items():
        upper = key.upper()
        if any(tok in upper for tok in SENSITIVE_ENV_TOKENS):
            continue
        if upper.startswith(SENSITIVE_ENV_PREFIXES):
            continue
        clean[key] = val
    return clean


def run_tool(
    tool: ToolSpec,
    args: dict[str, Any],
    *,
    workspace: Path,
    timeout: int = 30,
    max_output: int = 8000,
) -> str:
    """Validate and execute an allowlisted tool with shell=False and scrubbed env."""
    try:
        argv = build_argv(tool, args, workspace)
    except ToolError as exc:
        return f"Validation error: {exc}"

    try:
        proc = subprocess.run(
            argv,
            cwd=str(workspace.resolve()),
            env=scrubbed_env(),
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
        )
    except subprocess.TimeoutExpired:
        return f"Error: command timed out after {timeout}s"
    except FileNotFoundError:
        return f"Error: executable not found: {argv[0]}"
    except OSError as exc:
        return f"Error executing command: {exc}"

    if proc.returncode == 0:
        out = proc.stdout or "(no output)"
    else:
        combined = (proc.stderr or proc.stdout or "").strip()
        out = f"Error (exit {proc.returncode}): {combined}" if combined else f"Error (exit {proc.returncode})"

    if len(out) > max_output:
        omitted = len(out) - max_output
        out = f"{out[:max_output]}\n... (truncated {omitted} chars)"
    return out
