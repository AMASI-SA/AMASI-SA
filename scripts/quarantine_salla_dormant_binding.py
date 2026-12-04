"""Preview or apply an owner-verified isolation using the deployed DB settings."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import PyMongoError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from salla_integration.binding_quarantine import BindingQuarantineRefused, quarantine_dormant_binding


async def run(args):
    uri, db_name = os.environ.get("MONGO_URL"), os.environ.get("DB_NAME")
    if not uri or not db_name:
        raise BindingQuarantineRefused("deployed_database_configuration_missing")
    client = AsyncIOMotorClient(uri, tz_aware=True, serverSelectionTimeoutMS=5000)
    try:
        return await quarantine_dormant_binding(
            client[db_name], merchant=args.merchant, owner=args.owner,
            active_id=args.active_id, dormant_id=args.dormant_id, apply=args.apply,
        )
    finally:
        client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--merchant", required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--active-id", required=True, type=ObjectId)
    parser.add_argument("--dormant-id", required=True, type=ObjectId)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(asyncio.run(run(args))))
    except BindingQuarantineRefused as exc:
        parser.exit(1, f"{exc}\n")
    except PyMongoError as exc:
        parser.exit(1, f"binding_quarantine_database_error ({type(exc).__name__})\n")


if __name__ == "__main__":
    main()
