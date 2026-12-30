#!/usr/bin/env bash
# Thin wrapper to run tiny-agent locally (zero deps) or in a Docker sandbox.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ -f "$SCRIPT_DIR/.env" ]]; then
    set -a
    # shellcheck disable=SC1091
    source "$SCRIPT_DIR/.env"
    set +a
fi

SANDBOX=false
WORKSPACE="."
PASS_ARGS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --sandbox)
            SANDBOX=true
            shift
            ;;
        -w|--workspace)
            WORKSPACE="$2"
            PASS_ARGS+=("$1" "$2")
            shift 2
            ;;
        *)
            PASS_ARGS+=("$1")
            shift
            ;;
    esac
done

if [[ "$SANDBOX" == "false" ]]; then
    export PYTHONPATH="$SCRIPT_DIR/src${PYTHONPATH:+:$PYTHONPATH}"
    exec python3 -m tiny_agent "${PASS_ARGS[@]}"
fi

if ! command -v docker >/dev/null 2>&1; then
    echo "error: docker is not installed" >&2
    exit 1
fi

if [[ ! -d "$WORKSPACE" ]]; then
    echo "error: workspace directory not found: $WORKSPACE" >&2
    exit 1
fi
WORKSPACE_ABS="$(cd "$WORKSPACE" && pwd)"

if [[ -z "$(docker images -q tiny-agent:latest 2>/dev/null)" ]]; then
    echo "Building tiny-agent:latest..." >&2
    docker build -t tiny-agent:latest "$SCRIPT_DIR" >&2
fi

# Strip host -w/--workspace flags because the container always mounts workspace at /workspace
DOCKER_ARGS=()
i=0
while [[ $i -lt ${#PASS_ARGS[@]} ]]; do
    if [[ "${PASS_ARGS[$i]}" == "-w" || "${PASS_ARGS[$i]}" == "--workspace" ]]; then
        i=$((i + 2))
        continue
    fi
    DOCKER_ARGS+=("${PASS_ARGS[$i]}")
    i=$((i + 1))
done

# Use -i (no -t) so piped stdin and clean stdout work reliably
exec docker run --rm -i \
    --read-only \
    --tmpfs /tmp \
    -v "$WORKSPACE_ABS:/workspace:ro" \
    -e OPENAI_API_KEY="${OPENAI_API_KEY:-}" \
    -e ANTHROPIC_API_KEY="${ANTHROPIC_API_KEY:-}" \
    -e LLM_API_KEY="${LLM_API_KEY:-}" \
    -e LLM_PROVIDER="${LLM_PROVIDER:-openai}" \
    -e LLM_MODEL="${LLM_MODEL:-}" \
    -e LLM_BASE_URL="${LLM_BASE_URL:-}" \
    -e NO_COLOR="${NO_COLOR:-}" \
    tiny-agent:latest \
    "${DOCKER_ARGS[@]}"
