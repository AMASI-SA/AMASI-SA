#!/usr/bin/env python3
"""Offline source audit: python3 -B scripts/verify_whatsapp_catalog_source.py [FILE|-].

Reads local JSON or stdin and emits only the pure Backend audit's safe report.
No application bootstrap, network, database, environment or credential access.
"""
import importlib.util
import json
from pathlib import Path
import sys

_path = Path(__file__).resolve().parents[1] / "backend/order_engine/whatsapp_catalog_source_readiness.py"
_spec = importlib.util.spec_from_file_location("_whatsapp_catalog_readiness_cli", _path)
readiness = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(readiness)


def main(argv=None, *, stdin=None, stdout=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    stdin = sys.stdin.buffer if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    if len(argv) > 1 or argv and argv[0].startswith("-") and argv[0] != "-":
        report = readiness._reject("invalid_usage")
    else:
        try:
            if not argv or argv == ["-"]:
                raw = stdin.read(readiness.MAX_INPUT_BYTES + 1)
            else:
                with open(argv[0], "rb") as source:
                    raw = source.read(readiness.MAX_INPUT_BYTES + 1)
            report = readiness.audit_bytes(raw)
        except (OSError, ValueError):
            report = readiness._reject("input_unreadable")
    stdout.write(json.dumps(report, sort_keys=True, separators=(",", ":")) + "\n")
    return 0 if report["ready"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
