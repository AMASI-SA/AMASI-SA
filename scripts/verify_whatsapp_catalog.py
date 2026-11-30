#!/usr/bin/env python3
"""Run focused catalog checks without booting unrelated production routers.

The namespace bootstrap only skips package __init__ registration. Tests import
the real catalog, auth, projection and Salla service modules; provider calls
are mocked in the tests. Network connections are denied during this command.
"""
from __future__ import annotations

import importlib.machinery
from pathlib import Path
import socket
import sys
import types
import unittest
from unittest.mock import patch


def bootstrap_namespaces():
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    sys.path.insert(0, str(root / "backend"))
    for name, path in (
        ("backend", root / "backend"),
        ("backend.order_engine", root / "backend/order_engine"),
        ("salla_integration", root / "backend/salla_integration"),
    ):
        module = types.ModuleType(name)
        module.__path__ = [str(path)]
        module.__package__ = name
        module.__spec__ = importlib.machinery.ModuleSpec(name, loader=None, is_package=True)
        sys.modules[name] = module
        if "." in name:
            parent, child = name.rsplit(".", 1)
            setattr(sys.modules[parent], child, module)


def main():
    bootstrap_namespaces()
    names = (
        "test_whatsapp_stage_service_auth",
        "test_whatsapp_catalog_route",
        "test_whatsapp_catalog_source_readiness",
        "test_whatsapp_catalog_paging",
        "test_whatsapp_catalog_scope_route",
        "test_whatsapp_catalog_discovery",
    )
    def deny_network(*_args, **_kwargs):
        raise RuntimeError("offline_catalog_checks_network_denied")

    with patch.object(socket.socket, "connect", deny_network), \
            patch.object(socket.socket, "connect_ex", deny_network), \
            patch.object(socket, "create_connection", deny_network):
        suite = unittest.defaultTestLoader.loadTestsFromNames(
            ["backend.order_engine." + name for name in names])
        result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() and not result.skipped else 1


if __name__ == "__main__":
    raise SystemExit(main())
