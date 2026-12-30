# tiny-agent

A sharp, minimal, pipeable, allowlist-only CLI micro-agent.

- **Zero runtime dependencies** — pure Python 3.9+ standard library (`urllib.request`, `subprocess`, `json`, `argparse`).
- **Strict allowlist execution** — tools are explicit `argv` arrays (`shell=False`, never a shell), with JSON Schema type/pattern checks, `Path.resolve()` workspace jailing, and scrubbed subprocess environments so API keys never leak to child commands.
- **True Unix I/O** — reads piped `stdin`, writes only the final result (or `--json`) to `stdout`, sends progress/errors to `stderr`, and returns meaningful exit codes (`0` done, `1` error, `2` max steps, `130` interrupted).
- **Provider-agnostic** — native support for OpenAI, any OpenAI-compatible endpoint (`LLM_BASE_URL` for Ollama, OpenRouter, vLLM, Groq), and Anthropic.
- **Optional read-only Docker sandbox** — tiny `python:3.12-slim` image with zero `pip install` steps.

## Quick Start

No virtual environment or `pip install` required to run from source:

```bash
export OPENAI_API_KEY=sk-...
# or: export ANTHROPIC_API_KEY=sk-ant-... LLM_PROVIDER=anthropic
# or local Ollama: export LLM_BASE_URL=http://localhost:11434/v1 LLM_MODEL=qwen2.5:7b

# Run directly from repo
./agent.sh "List Python files in workspace and summarize what they do" -w ./workspace

# Or install editable as a CLI command
pip install -e .
tiny-agent "Find TODO comments" -w ./workspace
```

### Piping & Composition

```bash
# Pipe stdin as context for a goal
git diff | tiny-agent --no-tools "Summarize the behavioral changes in 3 bullets"

# Pipe prompt directly
echo "Count lines in workspace/example.py" | tiny-agent -w ./workspace

# Compose multiple allowlist profiles (later files override by tool name)
tiny-agent -t profiles/files.json -t profiles/git.json "What changed recently?"

# Structured JSON output for scripts / CI
tiny-agent --json -q "Find all TODO comments" -w ./workspace | jq -r '.output'
```

### Read-Only Docker Sandbox

```bash
./agent.sh --sandbox -w ./workspace "Find all TODO comments"

# Pipe stdin into the sandboxed container
git diff | ./agent.sh --sandbox --no-tools "Flag any risky changes"
```

## Tool Allowlist Format (`commands.json` / `profiles/*.json`)

Every tool declares an explicit `argv` array — never a shell command string:

```json
[
  {
    "name": "search_content",
    "description": "Search recursively for text in files using grep",
    "argv": ["grep", "-rn", "--", "{text}", "{path}"],
    "parameters": {
      "type": "object",
      "properties": {
        "text": { "type": "string", "description": "Pattern to search for" },
        "path": { "type": "string", "format": "path", "default": ".", "description": "Path inside workspace" }
      },
      "required": ["text"]
    }
  }
]
```

Key safety guarantees in [`src/tiny_agent/tools.py`](src/tiny_agent/tools.py):

1. **`shell=False` always** — each `argv` element is passed directly to `execve`; user values are never word-split or parsed by a shell.
2. **Inline token interpolation** — supports `"--max-depth={depth}"`, `"+{size}"`, `"{commit}:{file}"` without shell parsing.
3. **Workspace path jail** — any parameter with `"format": "path"` (or listed in `"path_params"`) is resolved with `Path.resolve()` and rejected if it escapes `--workspace` (including via `..` or symlinks).
4. **Strict parameter validation** — rejects unknown keys, validates types (`string`, `integer`, `number`, `boolean`), `minimum`/`maximum`, `enum`, and `pattern`.
5. **Scrubbed child environment** — `*_API_KEY`, `*_TOKEN`, `*_SECRET`, `OPENAI_*`, `ANTHROPIC_*`, `LLM_*`, etc. are stripped before spawning subprocesses.

### Included Profiles

| Profile | Tools |
|---|---|
| `commands.json` | Default read-only set (`list_files`, `read_file`, `find_files`, `search_content`, `count_lines`, `disk_usage`) |
| `profiles/files.json` | Directory listing, reading, `find`, `file`, `stat`, `du`, large-file search |
| `profiles/text.json` | `grep`, case-insensitive search, `head`, `tail`, `wc` |
| `profiles/git.json` | Read-only `git status`, `log`, `diff`, `branch`, `show` |
| `profiles/data.json` | `jq` query/validate, CSV `head`/`cut`/`sort`/`wc` |
| `profiles/logs.json` | Log discovery, `tail`/`head`, error/warning grep & counts, size |
| `profiles/code.json` | Extension search, TODO scan, Python imports, `py_compile`, `git log` |
| `profiles/devops.json` | Dockerfiles, compose files, manifests, `df`, `free`, `uptime` |

List loaded tools anytime with `tiny-agent --list-tools` (or `-t profiles/git.json --list-tools`).

## CLI Options & Environment Variables

| Flag | Env Var | Default | Description |
|---|---|---|---|
| `-t, --tools FILE` | — | `./commands.json` | Allowlist JSON file (repeatable) |
| `--no-tools` | — | `false` | Disable all tools |
| `--list-tools` | — | `false` | Show loaded tools and exit |
| `-w, --workspace DIR` | — | `.` | Working directory & path jail root |
| `-p, --provider` | `LLM_PROVIDER` | `openai` | `openai` or `anthropic` |
| `-m, --model` | `LLM_MODEL` | `gpt-4o-mini` / `claude-sonnet-4-20250514` | Model ID |
| `--base-url` | `LLM_BASE_URL` | provider default | Custom API base URL |
| `--max-steps` | `MAX_STEPS` | `20` | Max tool/LLM iterations |
| `--timeout` | `COMMAND_TIMEOUT` | `30` | Per-command timeout (seconds) |
| `--json` | — | `false` | Output structured JSON to `stdout` |
| `-q, --quiet` | — | `false` | Suppress progress on `stderr` |
| `-v, --verbose` | — | `false` | Show steps, model text, tool previews |

## Programmatic Usage

```python
from pathlib import Path
from tiny_agent import AgentConfig, load_tools, run_agent

tools = load_tools([Path("commands.json")])
result = run_agent(
    "Count lines in example.py",
    tools,
    AgentConfig(provider="openai", model="gpt-4o-mini", workspace=Path("workspace")),
)
print(result.output)
```

## Architecture

```text
src/tiny_agent/
├── llm.py    # Zero-dep stdlib HTTP client (OpenAI-compatible + Anthropic)
├── tools.py  # Allowlist loader, schema + path-jail validator, scrubbed subprocess runner
├── core.py   # Pure callback-driven agent loop
└── cli.py    # Pipeable Unix CLI
```

## Running Tests

```bash
python3 -m unittest discover -s tests -v
# or if pytest is installed:
pytest
```

## License

MIT — see [LICENSE](LICENSE).
