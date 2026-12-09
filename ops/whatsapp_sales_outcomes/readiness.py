#!/usr/bin/env python3
"""Sales outcome activation readiness; offline unless a database mode is named.

--check-db is read-only. --install-indexes explicitly installs only the
reviewed handoff/review indexes and non-unique native-source query indexes.
Neither mode creates an order, accounting entry, handoff, or financial review.
No service flags, credentials, deployments, or WhatsApp messages are changed.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

from credential_support import SafeProblem, load_environment
from prepare_credentials import configuration_plan, Parser


def report_template():
    return {"schema": "whatsapp_sales_outcome_readiness_v1", "configuration_ready": False,
            "database_checked": False, "database_ready": None, "indexes_installed": False,
            "index_changes_may_have_started": False, "runtime_changed": False,
            "feature_enabled": False, "issues": []}


def configured(environ):
    report = report_template()
    plan = configuration_plan(environ)
    report["issues"] = plan["issues"][:]
    if plan["missing_scopes"]:
        report["issues"].append("missing_purpose_credentials")
    if not environ.get("MONGO_URL") or not environ.get("DB_NAME"):
        report["issues"].append("database_configuration_missing")
    report["feature_enabled"] = environ.get("AMASI_WHATSAPP_SALES_HANDOFF_ENABLED", "0") == "1"
    report["payment_observation_enabled"] = environ.get("AMASI_WHATSAPP_OUTCOME_OBSERVATION_ENABLED", "0") == "1"
    report["manual_order_pilot_enabled"] = environ.get("MEZAN_MANUAL_SALLA_ORDER_PILOT_ENABLED", "0") == "1"
    report["configuration_ready"] = not report["issues"]
    return report


async def inspect_database(db, *, owner, install=False):
    from salla_order_creation.manual_handoff import install_indexes, require_indexes
    from salla_order_creation.manual_draft import _owner
    from order_engine.whatsapp_financial_outcome import (
        install_financial_outcome_indexes, verify_financial_outcome_indexes,
    )
    user = await asyncio.wait_for(db.users.find_one({"id": owner}), timeout=2)
    try:
        if _owner(user) != owner:
            raise ValueError()
    except Exception:
        raise SafeProblem("configured_owner_not_active") from None
    if install:
        await install_indexes(db)
        await install_financial_outcome_indexes(db)
    await require_indexes(db)
    await verify_financial_outcome_indexes(db)
    return {"database_ready": True, "indexes_installed": install}


async def database_mode(environ, report, *, install=False):
    client = None
    try:
        from motor.motor_asyncio import AsyncIOMotorClient
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
        client = AsyncIOMotorClient(environ["MONGO_URL"], serverSelectionTimeoutMS=2000,
                                   connectTimeoutMS=2000, socketTimeoutMS=5000, tz_aware=True)
        db = client[environ["DB_NAME"]]
        report["database_checked"] = True
        # This status intentionally survives a timeout/partial migration. An
        # operator can safely retry the idempotent installation after review.
        report["index_changes_may_have_started"] = install
        result = await asyncio.wait_for(inspect_database(db,
            owner=environ["MEZAN_ASSISTED_SALLA_OWNER_ID"], install=install), timeout=30)
        report.update(result)
    except SafeProblem as exc:
        report["issues"].append(str(exc))
        report["database_ready"] = False
    except Exception:
        report["issues"].append("database_or_required_indexes_unavailable")
        report["database_ready"] = False
    finally:
        if client is not None:
            client.close()
    return report


def main(argv=None, environ=None):
    report = report_template()
    try:
        parser = Parser(description=__doc__)
        parser.add_argument("--env-file")
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--check-db", action="store_true")
        mode.add_argument("--install-indexes", action="store_true")
        args = parser.parse_args(argv)
        effective, conflict = load_environment(os.environ if environ is None else environ, args.env_file)
        if conflict:
            raise SafeProblem("env_overlay_conflict")
        report = configured(effective)
        if (args.check_db or args.install_indexes) and report["configuration_ready"]:
            report = asyncio.run(database_mode(effective, report, install=args.install_indexes))
    except SafeProblem as exc:
        report["issues"].append(str(exc))
    print(json.dumps(report, sort_keys=True))
    return 0 if report["configuration_ready"] and not report["issues"] else 2


if __name__ == "__main__":
    sys.exit(main())
