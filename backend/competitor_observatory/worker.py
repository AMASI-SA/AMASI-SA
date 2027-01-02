"""Explicit, observatory-scoped HTTPS worker. Importing starts no work.

The application retains scheduling, Mongo and result publication. ``configure``
exports a minimal private approval descriptor; it never provisions an identity.
The collection and preview consumers are independently launched roles.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import signal
import sys

from .private_config import load_private_config


def _arguments():
    parser = argparse.ArgumentParser(description="Isolated public catalogue observation worker")
    parser.add_argument("command", choices=["check-config", "configure", "seed", "once", "serve", "preview-serve"])
    parser.add_argument("--user-id", help="Legacy option; HTTPS identity is bound by the owner workflow")
    parser.add_argument("--manual-only", action="store_true", help="Legacy option; scheduling is governed by the application")
    parser.add_argument("--interval", type=int, default=30, choices=range(10, 301), metavar="10..300")
    return parser.parse_args()


async def _serve_https(kind, config, *, once=False, interval=30):
    from .https_worker import HTTPSWorkerClient, load_worker_files
    from .provider_cooldown import ProviderCooldown, ProviderCooldownError

    approval, credential = load_worker_files()
    state_path = os.environ.get("COMPETITOR_OBSERVATORY_COOLDOWN_FILE")
    if not once and not state_path:
        raise ProviderCooldownError()
    cooldown = ProviderCooldown(state_path)
    cooldown.remaining()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    installed = []
    interpreter_key = "COMPETITOR_OBSERVATORY_WORKER_PYTHON"
    added_interpreter = False
    try:
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
                installed.append(sig)
            except NotImplementedError:
                pass
        if interpreter_key not in os.environ:
            os.environ[interpreter_key] = sys.executable
            added_interpreter = True
        async with HTTPSWorkerClient(approval.api_origin, credential, approval, config, cooldown=cooldown) as client:
            while not stop.is_set():
                remaining = cooldown.remaining()
                if remaining:
                    if once:
                        print(json.dumps({"results": 0, "worker_started": True, "provider_waiting": True}))
                        return 0
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=min(60, remaining))
                    except asyncio.TimeoutError:
                        continue
                    break
                # Each task owns and awaits its browser cleanup, including on
                # cancellation or lease loss. SIGTERM drains the current task.
                receipt = await client.run_once(kind)
                if once:
                    print(json.dumps({"results": int(receipt is not None), "worker_started": True}))
                    return 0
                try:
                    await asyncio.wait_for(stop.wait(), timeout=interval)
                except asyncio.TimeoutError:
                    continue
        return 0
    finally:
        if added_interpreter and os.environ.get(interpreter_key) == sys.executable:
            os.environ.pop(interpreter_key, None)
        for sig in installed:
            loop.remove_signal_handler(sig)


async def run(args):
    config = load_private_config()
    if args.command == "check-config":
        print(json.dumps({"configured": bool(config.get("profiles")), "profiles": len(config.get("profiles") or []),
                          "scheduled_slots": len(config.get("schedule_times") or []),
                          "timezone": config.get("timezone", "Asia/Riyadh"), "worker_started": False,
                          "transport": "https"}))
        return 0
    if args.command == "seed":
        raise ValueError("owner_workflow_required")
    if getattr(args, "user_id", None):
        raise ValueError("worker_owner_selection_not_supported")
    if getattr(args, "manual_only", False):
        raise ValueError("worker_scheduling_requires_owner_workflow")
    if not isinstance(config, dict) or not config.get("profiles"):
        raise ValueError("worker_private_configuration_required")
    if args.command == "configure":
        from .https_worker import configuration_descriptor

        # This command's sole output is an explicit descriptor export. Operators
        # retain it privately; no raw credential or local execution profile is in it.
        print(json.dumps(configuration_descriptor(config), ensure_ascii=True, sort_keys=True))
        return 0
    if args.command == "preview-serve":
        return await _serve_https("preview", config, interval=1)
    return await _serve_https("collection", config, once=args.command == "once", interval=args.interval)


def main():
    args = _arguments()
    try:
        return asyncio.run(run(args))
    except ValueError as exc:
        # Stable internal codes only. Never print exception text, URL or identity.
        code = getattr(exc, "code", None)
        known = {"owner_workflow_required", "worker_owner_selection_not_supported",
                 "worker_scheduling_requires_owner_workflow"}
        if type(exc) is ValueError and exc.args and exc.args[0] in known:
            code = exc.args[0]
        if (not isinstance(code, str) or not re.fullmatch(r"[a-z_]{1,100}", code)
                or not code.startswith("worker_") and code not in known):
            code = "observatory_worker_configuration_invalid"
        print(json.dumps({"error": code}))
        return 2
    except OSError:
        print(json.dumps({"error": "observatory_worker_configuration_invalid"}))
        return 2
    except KeyboardInterrupt:
        return 0
    except Exception:
        print(json.dumps({"error": "observatory_worker_failed", "retryable": True}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
