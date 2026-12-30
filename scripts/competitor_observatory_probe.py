"""Capture private source acceptance evidence outside the public checkout.

Run with the dedicated worker interpreter. This script does not connect to the
application database and cannot modify accounting, inventory or orders.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
from datetime import datetime, timezone

CHECKOUT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CHECKOUT / "backend"))
from competitor_observatory.collector import collect_source, preview_source
from competitor_observatory.private_config import load_private_config


async def run(args):
    config = load_private_config(args.config)
    output = Path(args.output).expanduser().resolve()
    if not output.is_absolute() or output == CHECKOUT or CHECKOUT in output.parents:
        raise SystemExit("Evidence output must be outside the repository")
    output.mkdir(parents=True, exist_ok=True)
    summaries = []
    for profile in config["profiles"]:
        if args.profile and args.profile != profile["id"]:
            continue
        if args.browser_channel:
            profile["browser_channel"] = args.browser_channel
        for index, source in enumerate(profile.get("sources", [])):
            if args.source is not None and args.source != index:
                continue
            metadata = {**source, "profile_id": profile["id"], "store_name": profile.get("store_name", "")}
            profile["_private_probe_dir"] = str(output / f"{profile['id']}-{index}-samples")
            result = await (preview_source(source["url"], config) if args.preview else collect_source(metadata, config))
            destination = output / f"{profile['id']}-{index}-{'preview' if args.preview else 'collection'}.json"
            destination.write_text(json.dumps({"source": metadata, "recorded_at": datetime.now(timezone.utc).isoformat(),
                                              "result": result}, ensure_ascii=False, indent=2), encoding="utf-8")
            summaries.append({"profile": profile["id"], "source_index": index, "complete": result.get("complete", False),
                              "supported": result.get("supported"), "sort_verified": result.get("sort_verified", False),
                              "count": len(result.get("products", result.get("sample", []))),
                              "private_sample_match": result.get("evidence", {}).get("private_sample_match"),
                              "reason": result.get("evidence", {}).get("reason")})
            print(json.dumps(summaries[-1]), flush=True)
    (output / "summary.json").write_text(json.dumps(summaries, indent=2), encoding="utf-8")
    if not summaries or any(not s["sort_verified"] or (not args.preview and (not s["complete"] or not s["private_sample_match"])) for s in summaries):
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=os.getenv("COMPETITOR_OBSERVATORY_CONFIG"))
    parser.add_argument("--output", required=True)
    parser.add_argument("--profile")
    parser.add_argument("--source", type=int)
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--browser-channel", choices=["chrome", "msedge"])
    asyncio.run(run(parser.parse_args()))
