#!/usr/bin/env bash
set -euo pipefail

# Unified, low-noise local check runner for humans and agents.
# Usage:
#   bash scripts/check.sh fast [file ...]   # Inner-loop static checks (<3s)
#   bash scripts/check.sh backend [args...] # Python lint, full pyright, pytest
#   bash scripts/check.sh frontend          # Frontend format, lint, typecheck, tests, build
#   bash scripts/check.sh full              # Full offline CI-equivalent verification

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

mode="${1:-fast}"
shift || true

run_ruff() {
    uv run --frozen ruff check tgdrive tests scripts
    uv run --frozen ruff format --check tgdrive tests scripts
}

changed_python_files() {
    if (( $# > 0 )); then
        for path in "$@"; do
            if [[ "$path" == *.py && -f "$path" ]]; then
                printf '%s\n' "$path"
            fi
        done
        return
    fi
    {
        git diff --name-only --diff-filter=ACMR HEAD -- '*.py' 2>/dev/null || true
        git ls-files --others --exclude-standard -- '*.py' 2>/dev/null || true
    } | sort -u
}

run_fast() {
    run_ruff
    mapfile -t py_files < <(changed_python_files "$@")
    if (( ${#py_files[@]} > 0 )); then
        uv run --frozen --all-groups pyright "${py_files[@]}"
    fi
    npm run lint --prefix website --silent
    npm run typecheck --prefix website --silent
    npm run format:check --prefix website --silent
}

run_backend() {
    run_ruff
    uv run --frozen --all-groups pyright
    uv run --frozen python -m pytest -q --tb=short "$@"
}

run_frontend() {
    npm run format:check --prefix website --silent
    npm run lint --prefix website --silent
    npm run typecheck --prefix website --silent
    npm run test:viewers --prefix website --silent
    npm test --prefix website --silent
    npm run build --prefix website --silent
}

run_full() {
    local tests=(uv run --frozen python -m pytest -q --tb=short)
    local mongo=true
    if ! docker info >/dev/null 2>&1; then
        mongo=false
    fi
    uv lock --check
    python3 scripts/check_release_version.py
    run_ruff
    uv run --frozen --all-groups pyright
    uv run --frozen --all-groups bandit -c pyproject.toml -r tgdrive -q
    if [[ "$mongo" == true ]]; then
        bash scripts/with-test-mongo.sh "${tests[@]}"
    else
        "${tests[@]}"
    fi
    run_frontend
    if [[ "$mongo" == false ]]; then
        printf '\nThe MongoDB tests were SKIPPED because Docker is not running. CI runs them.\n' >&2
    fi
}

case "$mode" in
    fast)
        run_fast "$@"
        ;;
    backend)
        run_backend "$@"
        ;;
    frontend)
        run_frontend
        ;;
    full)
        run_full
        ;;
    -h|--help|help)
        sed -n '3,10p' "$0" | sed 's/^# \{0,1\}//'
        ;;
    *)
        printf 'Unknown mode: %s (expected: fast, backend, frontend, full)\n' "$mode" >&2
        exit 2
        ;;
esac
