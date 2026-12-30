# Changelog

All notable changes to this project will be documented in this file.

## [0.4.0] - 2026-12-30

### Changed
- **Zero runtime dependencies**: replaced `openai`, `anthropic`, and `flask` with a pure Python 3.9+ standard library implementation (`src/tiny_agent/`).
- **Strict `argv`-only tool allowlists**: replaced error-prone string command templates with explicit `argv` arrays, full JSON Schema type/pattern/range validation, `Path.resolve()` workspace path jailing, and scrubbed child process environments.
- **Fixed Anthropic & OpenAI-compatible support**: proper message/tool translation for both Anthropic `/v1/messages` and OpenAI `/chat/completions` (including custom `LLM_BASE_URL` endpoints like Ollama/OpenRouter/vLLM), retrying only transient `429`/`5xx`/network errors.
- **Unix-first CLI**: added automatic piped `stdin` support, repeatable `--tools` profile composition, `--no-tools`, `--list-tools`, `--json`, and structured exit codes (`0`/`1`/`2`/`130`).
- **Consolidated profiles**: replaced broken `templates/` and `examples/` with 7 tested `argv`-only profiles in `profiles/`.
- **Fixed Docker sandbox**: non-root, read-only container running `python -m tiny_agent` with zero `pip install` steps and pipe-safe `agent.sh --sandbox`.

### Removed
- Legacy `agent.py`, Flask HTTP API (`agent_api.py`), unsafe auto-detect CLI mode (`cli_commands.py`), and partial interactive REPL (`agent_cli.py`).

## [0.3.0] - 2025-11-23

- Command execution fixes and documentation updates.

## [0.2.0] - 2025-11-18

- Unix-style I/O and verbosity controls.

## [0.1.0] - 2025-11-17

- Initial release.
