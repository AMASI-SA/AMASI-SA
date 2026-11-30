#!/usr/bin/env bash
# Run the independently hash-checked evidence helper, never checkout its branch.
set -eu
umask 077
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
cd /app
exec python3 -B "$script_dir/catalog_2229.py" "$@"
