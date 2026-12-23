#!/usr/bin/env bash
# Everything that can say no before a commit does, in one command.
#
#   ./scripts/check.sh              lint, typecheck, the Python suite, the web suite
#   ./scripts/check.sh --fast       …without the Python suite (~1m15s across 8 workers)
#   ./scripts/check.sh --release    …plus the install and real embedder checks
#
# There is no CI behind this. That is a choice, not an omission: YuriOS is installed
# from a checkout onto one machine, its test suite drives a voice stack and a GPU
# through fakes, and the thing most worth checking — that the wheel installs and its
# dependencies still resolve — is exactly what a hosted runner would have to fake
# hardest. So the gate runs here, on the machine that has the venv, and it runs all
# of it rather than a sampling.
#
# Every stage runs even if an earlier one failed, because "lint failed" should not
# hide "and eleven tests are broken". The exit code is the count of stages that
# failed, and the summary at the end names them.
set -uo pipefail   # NOT -e: a failing stage is data, not the end of the run

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR" || exit 1

FAST=false
RELEASE=false

usage() {
    cat <<'EOF'
Usage: ./scripts/check.sh [options]

  --fast      Skip the Python test suite (~1m15s across 8 workers; set
              PYTEST_WORKERS to change that, 0 for serial). Lint, typecheck and
              the web suite still run — seconds, and they catch most of what a
              half-finished edit does.
  --release   Also run scripts/smoke_install.sh against Python 3.11, the floor in
              requires-python: build the wheel, install it, resolve the declared
              dependency set. Check the real embedder with cached weights and a
              fresh download. Run before tagging, or after touching dependencies.
  -h, --help  Show this help

Needs the dev tools: pip install -e ".[dev]"  (and `cd web && npm install`).
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --fast)    FAST=true ;;
        --release) RELEASE=true ;;
        -h|--help) usage; exit 0 ;;
        *)         printf 'Error: unknown option %s\n' "$1" >&2; usage >&2; exit 1 ;;
    esac
    shift
done

# The repo's own venv if there is one — the tools live there, and a global `ruff`
# would be checking this project with another project's version.
PY="$ROOT_DIR/.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3 || command -v python)"
[ -n "$PY" ] || { printf 'Error: no python found\n' >&2; exit 1; }

FAILED=()
STAGE=""

start() { STAGE="$1"; printf '\n\033[1m==> %s\033[0m\n' "$1"; }
verdict() {
    if [ "$1" -eq 0 ]; then
        printf '    ok\n'
    else
        printf '    FAILED\n'
        FAILED+=("$STAGE")
    fi
}
# A tool that is not installed is not a pass. It is its own kind of failure, and
# saying which one it is beats a stage that silently did nothing.
missing() {
    printf '    NOT INSTALLED — %s\n' "$1"
    FAILED+=("$STAGE (not installed)")
}

# --- lint -------------------------------------------------------------------------
start "ruff"
if "$PY" -m ruff --version >/dev/null 2>&1; then
    "$PY" -m ruff check .
    verdict $?
elif command -v ruff >/dev/null 2>&1; then
    ruff check .
    verdict $?
else
    missing 'pip install -e ".[dev]"'
fi

# --- typecheck --------------------------------------------------------------------
# Green today only because [tool.mypy]'s overrides list the modules that predate it —
# see the comment there. New code is checked; that list may only shrink.
start "mypy"
if "$PY" -m mypy --version >/dev/null 2>&1; then
    "$PY" -m mypy
    verdict $?
else
    missing 'pip install -e ".[dev]"'
fi

# --- the Python suite -------------------------------------------------------------
# Offline by construction (SPEC §13): fake voice backends, a fake tool runner, an
# in-memory MCP session, a VirtualClock. It needs no model, no GPU and no network.
#
# Run in parallel: ~7m40s serial, ~1m15s across 8 workers, and a gate nobody waits
# for is a gate that gets skipped. Eight rather than `auto` because each worker pays
# a one-off ~24s importing torch through sentence-transformers — past 8 that startup
# costs more than the extra parallelism buys (on a 20-core box `-n auto` measured
# SLOWER than `-n 8`). Override for a machine with a different shape:
#     PYTEST_WORKERS=4 ./scripts/check.sh
# PYTEST_WORKERS=0 runs the old serial way, which is what to do when a failure needs
# a readable traceback — xdist interleaves output from eight workers.
PYTEST_WORKERS="${PYTEST_WORKERS:-8}"
if [ "$FAST" = true ]; then
    printf '\n\033[1m==> pytest\033[0m\n    skipped (--fast)\n'
else
    start "pytest"
    # No xdist installed is not a failure — it is an older [test] extra, so fall
    # back to serial rather than refusing to run the suite at all.
    if [ "$PYTEST_WORKERS" != "0" ] && "$PY" -c 'import xdist' >/dev/null 2>&1; then
        "$PY" -m pytest -q -n "$PYTEST_WORKERS"
    else
        "$PY" -m pytest -q
    fi
    verdict $?
fi

# --- the web suite ----------------------------------------------------------------
start "web tests"
if [ ! -d web/node_modules ]; then
    missing 'cd web && npm install'
elif ! command -v npm >/dev/null 2>&1; then
    missing 'install Node (install.sh does this via nvm)'
else
    ( cd web && npm test --silent )
    verdict $?
fi

# --- does it install --------------------------------------------------------------
start "desktop shell tests"
if command -v npm >/dev/null 2>&1; then
    ( cd desktop-shell && npm test --silent )
    verdict $?
else
    missing 'install Node (install.sh does this via nvm)'
fi

# --- the 3D world engine (SPEC §27.5, §40.13) -------------------------------------
# Typecheck, architecture boundary rules, vitest unit/integration suite, and
# production build. Playwright e2e tests remain opt-in outside the gate.
start "engine"
if [ ! -d engine/node_modules ]; then
    missing 'cd engine && npm ci'
elif ! command -v npm >/dev/null 2>&1; then
    missing 'install Node >=22.18 (install.sh does this via nvm)'
else
    ( cd engine && npm run check )
    verdict $?
fi

if [ "$RELEASE" = true ]; then
    start "install smoke test"
    ./scripts/smoke_install.sh --python 3.11
    verdict $?

    # Pytest uses FakeEmbedder, so dependency resolution alone cannot establish
    # that the real sentence-transformers backend still loads and embeds. The
    # cold run also exercises the first download on a new installation.
    start "embedder (cached)"
    "$PY" scripts/check_embedder.py
    verdict $?

    start "embedder (cold download)"
    "$PY" scripts/check_embedder.py --cold
    verdict $?
fi

# --- the verdict ------------------------------------------------------------------
printf '\n'
if [ ${#FAILED[@]} -eq 0 ]; then
    printf '\033[1mAll checks passed.\033[0m\n'
    [ "$FAST" = true ] && printf 'Note: the Python suite did not run (--fast).\n'
    [ "$RELEASE" = false ] && printf 'Before a release, run with --release for the install and embedder checks.\n'
    exit 0
fi
printf '\033[1m%d failed:\033[0m %s\n' "${#FAILED[@]}" "$(printf '%s; ' "${FAILED[@]}")"
exit "${#FAILED[@]}"
