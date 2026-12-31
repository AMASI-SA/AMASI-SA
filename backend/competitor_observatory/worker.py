"""Explicitly launched browser worker; never started by the web application.

Run: python -m competitor_observatory.worker check-config
Set PYTHONPATH=backend, an external COMPETITOR_OBSERVATORY_CONFIG, and the
dedicated worker connection environment variables documented in the task guide.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal

from .private_config import load_private_config


def _arguments():
    parser = argparse.ArgumentParser(description="Isolated public catalogue observation worker")
    parser.add_argument("command", choices=["check-config", "seed", "once", "serve"])
    parser.add_argument("--user-id", help="Explicit account from the private configuration user_ids allowlist")
    parser.add_argument("--manual-only", action="store_true", help="Process queued jobs without scheduling")
    parser.add_argument("--interval", type=int, default=30, choices=range(10, 301), metavar="10..300")
    return parser.parse_args()


def _accounts(config, selected):
    accounts = config.get("user_ids") or []
    if not isinstance(accounts, list) or not all(isinstance(value, str) and value.strip() for value in accounts):
        raise ValueError("worker_account_allowlist_invalid")
    if selected:
        if selected not in accounts:
            raise ValueError("worker_account_not_allowed")
        return [selected]
    return list(dict.fromkeys(accounts))


async def run(args):
    config = load_private_config()
    accounts = _accounts(config, args.user_id)
    if args.command == "check-config":
        print(json.dumps({"configured": bool(config.get("profiles")), "profiles": len(config.get("profiles") or []),
                          "accounts": len(accounts), "scheduled_slots": len(config.get("schedule_times") or []),
                          "timezone": config.get("timezone", "Asia/Riyadh"), "worker_started": False}))
        return 0
    if not accounts or not config.get("profiles"):
        raise ValueError("worker_private_configuration_required")
    # No dotenv loading and no implicit fallback to operational credentials.
    mongo_url = os.environ.get("COMPETITOR_OBSERVATORY_MONGO_URL")
    database = os.environ.get("COMPETITOR_OBSERVATORY_DB_NAME")
    if not mongo_url or not database:
        raise ValueError("worker_explicit_database_configuration_required")
    from motor.motor_asyncio import AsyncIOMotorClient
    from .service import ObservatoryService
    from . import collector

    client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, connectTimeoutMS=5000,
                               socketTimeoutMS=20000, maxPoolSize=4, retryWrites=True)
    service = ObservatoryService(client[database], collector=collector, config=config)
    try:
        await service.initialize()
        if args.command == "seed":
            if not args.user_id:
                raise ValueError("seed_requires_one_explicit_account")
            count = 0
            for profile in config["profiles"]:
                for source in profile.get("sources") or []:
                    await service.save_source(accounts[0], {"url": source["url"], "profile_id": profile["id"],
                                                          "scope": source.get("scope"), "sort": "best_selling"})
                    count += 1
            print(json.dumps({"sources_saved": count, "scheduled": False}))
            return 0
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:
                pass
        while True:
            processed = 0
            for account in accounts:
                if not args.manual_only:
                    await service.enqueue_due(account)
                results = await service.run_pending(user_id=account, limit=1)
                processed += int(results.get("processed", 0)) if isinstance(results, dict) else len(results)
            if args.command == "once":
                print(json.dumps({"accounts_processed": len(accounts), "results": processed}))
                return 0
            try:
                await asyncio.wait_for(stop.wait(), timeout=args.interval)
                return 0
            except asyncio.TimeoutError:
                continue
    finally:
        client.close()


def main():
    args = _arguments()
    try:
        return asyncio.run(run(args))
    except (ValueError, OSError):
        # Exception text, Mongo URIs, source URLs and customer identities are private.
        print(json.dumps({"error": "observatory_worker_configuration_invalid"}))
        return 2
    except KeyboardInterrupt:
        return 0
    except Exception:
        print(json.dumps({"error": "observatory_worker_failed", "retryable": True}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
