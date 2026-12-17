#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
if [[ ! -f build/clangd/build.ninja ]]; then
    uv run --no-sync python scripts/configure-clangd.py
fi
cmake --build build/clangd --target update_mew_core_stub
