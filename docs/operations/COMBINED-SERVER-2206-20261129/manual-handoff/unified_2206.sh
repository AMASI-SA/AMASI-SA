#!/usr/bin/env bash
set -euo pipefail
exec python3 -B "$(dirname -- "$0")/unified_2206.py" "$@"
