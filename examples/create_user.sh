#!/usr/bin/env bash
# Wrapper for examples/create_user.py.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-python3}"

exec "$PYTHON" "$ROOT/examples/create_user.py" "$@"
