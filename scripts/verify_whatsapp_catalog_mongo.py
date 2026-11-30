#!/usr/bin/env python3
"""Required real-Mongo gate; only the disposable localhost:27017 service is allowed.

No environment URI, credentials, application startup, provider request or
production database is used. An unavailable MongoDB is a failure, never a skip.
The tests clean only their own UUID-prefixed, ownership-checked databases.
"""
from __future__ import annotations

import socket
import unittest
from unittest.mock import patch

from verify_whatsapp_catalog import bootstrap_namespaces


def _allowed(address):
    return (type(address) is tuple and len(address) == 2
            and address[0] == "127.0.0.1"
            and type(address[1]) is int and address[1] == 27017)


def main():
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def local_connect(sock, address):
        if sock.family != socket.AF_INET or not _allowed(address):
            raise RuntimeError("catalog_mongo_test_nonlocal_network_denied")
        return original_connect(sock, address)

    def local_connect_ex(sock, address):
        if sock.family != socket.AF_INET or not _allowed(address):
            raise RuntimeError("catalog_mongo_test_nonlocal_network_denied")
        return original_connect_ex(sock, address)

    with patch.object(socket.socket, "connect", local_connect), \
            patch.object(socket.socket, "connect_ex", local_connect_ex):
        bootstrap_namespaces()
        suite = unittest.defaultTestLoader.loadTestsFromName(
            "backend.order_engine.test_whatsapp_catalog_mongo")
        result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.wasSuccessful() and not result.skipped and result.testsRun == 6:
        print("WHATSAPP_CATALOG_REAL_MONGO_ACCEPTANCE_PASS")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
